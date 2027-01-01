"""Write what is generated from the register maps, or check that it is so.

Usage: uv run python tools/regs.py {check,write} FILE...

🎓 A register map says what a block's registers are: where each one is,
which bits of it mean what, and what firmware may do to them. They are
written once, in SystemRDL (the files in regs/), which is the language
the industry writes them in.

Each file named is compiled. One that describes a block has an `addrmap`
named after the file, and three things come from it:

- a C header, which the models and the Zephyr drivers both include,
- a Python module, for the stand-ins and the board descriptions,
- and the table of registers on the block's page in docs/models, between
  the markers `<!-- regs:<block> start -->` and `<!-- regs:<block> end -->`.

A file with no `addrmap` holds what other files include, and nothing
comes from it.

🎓 SystemRDL calls a few registers together a `regfile`, and a block that
has the same few for each of several things has an array of them. What is
generated says where the first is, how far apart they are and how many
there are, and then each register's offset from the start of its own.

A block's file may define a type of register for other blocks to have as
well, by including the file. Such a register is then at the same place in
every block that has it, or the maps are refused: that is what lets one
piece of a driver serve all of them.

A word of a message can say one thing in one case and another in another.
Its register then has a second name, in the property `also`, and what is
generated has both, at the one offset.

`write` writes the files. `check` exits non-zero if one is not what
`write` would leave, or if a register map does not compile. tools/lint.py
runs `check`, or `write` with --fix. Run it from the top of the repo.

💡 The compiler is borrowed: systemrdl-compiler (MIT). The three writers
are ours, though PeakRDL has exporters for C, Python and Markdown, because
what is wanted here is small and of a particular shape. The header is
nothing but `#define`, so that C++ and Zephyr's C can share it and
Zephyr's clang-format leaves it alone. The module is plain numbers, where
peakrdl-python makes a whole layer for driving registers. The table is
one row for a register, in a page that is otherwise written by hand.
"""

import argparse
import sys
import textwrap
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import generated
from systemrdl.compiler import RDLCompiler
from systemrdl.component import Addrmap
from systemrdl.messages import RDLCompileError
from systemrdl.node import RegfileNode, RegNode
from systemrdl.rdltypes.builtin_enums import OnWriteType

#: Where the C headers go: the one directory that both the simulator's
#: build and a Zephyr build have on their include path, and that is in
#: the wheel, where firmware is built from.
HEADERS = Path("python/socpuppet/zephyr_module/include/socpuppet/regs")

#: Where the Python modules go: inside the package.
MODULES = Path("python/socpuppet/regs")
#: The pages that have the tables: a block's table is on its model's page.
PAGES = Path("docs/models")

#: The kind of place a block's table goes in: `<!-- regs:<block> start -->`.
KIND = "regs"

#: How wide generated text is, comments included.
COLUMNS = 78


class Refused(Exception):
    """What stops the files being generated, though every map compiles."""


@dataclass(frozen=True)
class Told:
    """One of the things a field can be told, or can say: a named value."""

    name: str
    value: int
    what: str | None


@dataclass(frozen=True)
class Field:
    """Some bits of a register that mean one thing."""

    name: str
    low: int
    high: int
    what: str | None
    #: Whether firmware reads it, and writes it.
    readable: bool
    writable: bool
    #: Whether writing a one is what clears it.
    write_one_to_clear: bool
    #: What it holds when it comes out of reset.
    reset: int
    told: tuple[Told, ...]

    @property
    def width(self) -> int:
        """How many bits it is."""
        return self.high - self.low + 1


@dataclass(frozen=True)
class Register:
    """One register of a block, or several in a row that are one thing."""

    name: str
    offset: int
    #: How many bits wide it is, and how many of it there are in a row.
    width: int
    count: int
    what: str | None
    fields: tuple[Field, ...]
    #: The type it is of, if that has a name, and the file that defines it.
    type: str | None
    defined_in: str

    @property
    def size(self) -> int:
        """How many bytes it takes, all of it."""
        return self.count * self.width // 8

    @property
    def reset(self) -> int:
        """What it holds when it comes out of reset, all its fields together."""
        return sum(field.reset << field.low for field in self.fields)


@dataclass(frozen=True)
class Array:
    """The same few registers several times over, a `regfile` in a row.

    Each register's offset is from the start of the one it is in.
    """

    name: str
    #: Where the first is, how many bytes from one to the next, and how many
    #: there are.
    offset: int
    stride: int
    count: int
    what: str | None
    registers: tuple[Register, ...]


@dataclass(frozen=True)
class Block:
    """A block's register map, as its SystemRDL file gives it."""

    #: What the file is called, less `.rdl`, and what it calls the block.
    name: str
    title: str
    what: str | None
    #: The file, as it was named to this tool.
    source: str
    #: How many bytes of address space the block takes.
    size: int
    registers: tuple[Register, ...]
    arrays: tuple[Array, ...]

    @property
    def offset_digits(self) -> int:
        """How many hexadecimal digits an offset in the block is written in."""
        return max(2, len(f"{self.size - 1:X}"))


@dataclass(frozen=True)
class Value:
    """A number, as each language that gets it writes it."""

    c: str
    python: str


@dataclass(frozen=True)
class Constant:
    """One name that a generated file gives a number, less the block's own."""

    name: str
    what: str | None
    value: Value


def main() -> int:
    """Check or write what the register maps named give. Returns the status."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=["check", "write"])
    parser.add_argument("files", nargs="+", metavar="FILE")
    args = parser.parse_args()

    try:
        blocks = [
            block for file in args.files if (block := read(file)) is not None
        ]
        problems = [*misplaced(blocks), *named_twice(blocks)]
        if problems:
            raise Refused("\n".join(problems))
        wanted = generated_from(blocks)
    except RDLCompileError:
        # The compiler has said what is wrong, and where.
        return 1
    except Refused as refused:
        print(refused)
        return 1
    return generated.settle(args.command, wanted, "the register maps")


def generated_from(blocks: Sequence[Block]) -> dict[Path, str]:
    """What each generated file holds, by its path from the top of the repo."""
    wanted: dict[Path, str] = {}
    for block in blocks:
        wanted[HEADERS / f"{block.name}.h"] = c_header(block)
        wanted[MODULES / f"{block.name}.py"] = python_module(block)
    return wanted | pages_with(
        {f"{KIND}:{block.name}": register_table(block) for block in blocks}
    )


def pages_with(tables: dict[str, str]) -> dict[Path, str]:
    """What each page that has a place for one of the tables should hold.

    `tables` are the blocks' tables, by the names of their places. A table
    that no page has a place for is refused, since the register map is
    then written down nowhere a reader would look. A place for a table
    that is not among them is left alone: it is for a block whose map was
    not named this time.
    """
    wanted, placed, problems = generated.pages(
        sorted(PAGES.glob("*.md")), tables
    )
    if problems:
        raise Refused("\n".join(problems))
    for name in tables:
        if name not in placed:
            raise Refused(
                f"No page in {PAGES} has a place for the table {name}. "
                f"Put `<!-- {name} start -->` and `<!-- {name} end -->` on "
                "two lines of the block's page, where its registers are "
                "written about."
            )
    return wanted


def read(file: str) -> Block | None:
    """The block a SystemRDL file describes, or None if it describes none."""
    compiler = RDLCompiler()
    compiler.compile_file(file)
    if not any(
        isinstance(defined, Addrmap)
        for defined in compiler.root.comp_defs.values()
    ):
        return None
    top = compiler.elaborate().top
    name = Path(file).stem
    if top.inst_name != name:
        raise Refused(
            f"{file}: the addrmap is called {top.inst_name}, and what is "
            "generated from a register map is named after its file. Call "
            f"the addrmap {name}, or the file {top.inst_name}.rdl."
        )
    size = top.get_property("block_size", default=None)
    if size is None:
        raise Refused(
            f"{file}: nothing says how big the block is. SystemRDL has no "
            "word for that, so the register maps here have a property of "
            "their own: give the addrmap `block_size = <bytes>;`."
        )
    arrays = [
        child
        for child in top.children(unroll=False)
        if isinstance(child, RegfileNode)
    ]
    for array in arrays:
        if not array.is_array:
            raise Refused(
                f"{file}: the regfile {array.inst_name} is there once, and "
                "would be registers with a longer name. Say how many there "
                f"are and how far apart, {array.inst_name}[<count>] @ <offset> "
                "+= <stride>;, or put its registers straight in the addrmap."
            )
    for register in (*top.registers(unroll=False), *arrays):
        if register.raw_address_offset + register.total_size > size:
            raise Refused(
                f"{file}: {register.inst_name} ends at "
                f"{register.raw_address_offset + register.total_size:#x}, "
                f"outside the block's {size:#x} bytes. Move it, or make "
                "`block_size` bigger."
            )
    return Block(
        name=name,
        title=top.get_property("name"),
        what=said(top.get_property("desc")),
        source=file,
        size=size,
        registers=tuple(
            each
            for register in top.registers(unroll=False)
            for each in by_each_name(register)
        ),
        arrays=tuple(compiled_array(array) for array in arrays),
    )


def compiled_array(array: RegfileNode) -> Array:
    """An array of blocks of registers, as this tool has it."""
    dimensions, stride = array.array_dimensions, array.array_stride
    # `read` has refused one that is not an array.
    assert dimensions is not None
    assert stride is not None
    return Array(
        name=array.inst_name,
        offset=array.raw_address_offset,
        stride=stride,
        count=dimensions[0],
        what=said(array.get_property("desc")),
        registers=tuple(
            each
            for register in array.registers(unroll=False)
            for each in by_each_name(register)
        ),
    )


def by_each_name(register: RegNode) -> Iterator[Register]:
    """Yield a register, and then the same by its second name, if it has one.

    By that name it says something else, in the whole of the word.
    """
    first = compiled(register)
    yield first
    also = register.get_property("also", default=None)
    if also is None:
        return
    whole = Field(
        name="VALUE",
        low=0,
        high=first.width - 1,
        what=None,
        readable=any(field.readable for field in first.fields),
        writable=any(field.writable for field in first.fields),
        write_one_to_clear=False,
        reset=first.reset,
        told=tuple(
            Told(told.name, told.value, said(told.what)) for told in also.told
        ),
    )
    yield replace(first, name=also.name, what=said(also.what), fields=(whole,))


def compiled(register: RegNode) -> Register:
    """A register as the compiler has it, as this tool does."""
    return Register(
        name=register.inst_name,
        offset=register.raw_address_offset,
        width=register.get_property("regwidth"),
        count=(register.array_dimensions or [1])[0],
        what=said(register.get_property("desc")),
        type=register.orig_type_name,
        # Every register here is compiled from a file, so where it is
        # defined is a place in a file, which has a name.
        defined_in=register.inst.def_src_ref.filename,  # type: ignore[union-attr]
        fields=tuple(
            Field(
                name=field.inst_name,
                low=field.low,
                high=field.high,
                what=said(field.get_property("desc")),
                readable=field.is_sw_readable,
                writable=field.is_sw_writable,
                write_one_to_clear=(
                    field.get_property("onwrite") == OnWriteType.woclr
                ),
                # A reset could name another field or a signal; the
                # maps here give only numbers.
                reset=field.get_property("reset") or 0,  # type: ignore[arg-type]
                told=tuple(
                    Told(member.name, member.value, said(member.rdl_desc))
                    for member in field.get_property("encode") or ()
                ),
            )
            for field in register.fields()
        ),
    )


def misplaced(blocks: Sequence[Block]) -> Iterator[str]:
    """Yield what is wrong with each shared register that is out of place.

    A register whose type another block's file defines is one that block
    shares, and it has to be where that block has it.
    """
    # Where each block has each named type of register of its own file's.
    shared: dict[tuple[Path, str | None], tuple[Block, Register]] = {
        (Path(block.source).resolve(), register.type): (block, register)
        for block in blocks
        for register in block.registers
        if register.type is not None
    }
    for block in blocks:
        for register in block.registers:
            sharing, theirs = shared.get(
                (Path(register.defined_in).resolve(), register.type),
                (block, register),
            )
            if sharing is not block and theirs.offset != register.offset:
                yield (
                    f"{block.source}: {register.name} is at "
                    f"{register.offset:#x}, and it is a {register.type}, "
                    f"which {sharing.source} shares and has at "
                    f"{theirs.offset:#x}. A shared register is at the same "
                    "place in every block that has it."
                )


def named_twice(blocks: Sequence[Block]) -> Iterator[str]:
    """Yield what is wrong with each name a block would give two things.

    A generated name is a register's, with a field's or a number's after
    it, so a register can be called what another register's field comes
    out as.
    """
    for block in blocks:
        seen: set[str] = set()
        for constants in paragraphs(block):
            for constant in constants:
                if constant.name in seen:
                    yield (
                        f"{block.source}: two things would be called "
                        f"{constant.name} in what is generated. A name is a "
                        "register's, then a field's or a number's, so call "
                        "one of the registers or fields something else."
                    )
                seen.add(constant.name)


def said(description: str | None) -> str | None:
    """A description on one line, however the file laid it out."""
    return None if description is None else " ".join(description.split())


def paragraphs(block: Block) -> Iterator[list[Constant]]:
    """Yield the block's constants: its size, and then a register at a time."""
    digits = block.offset_digits
    yield [
        Constant(
            "SIZE",
            "How many bytes of address space the block takes.",
            hexadecimal(block.size, digits),
        )
    ]
    for register in block.registers:
        yield of_register(register, digits)
    for array in block.arrays:
        yield [
            Constant(array.name, array.what, hexadecimal(array.offset, digits)),
            Constant(
                f"{array.name}_STRIDE", None, hexadecimal(array.stride, digits)
            ),
            Constant(f"{array.name}_COUNT", None, number(array.count)),
        ]
        for register in array.registers:
            yield [
                replace(constant, name=f"{array.name}_{constant.name}")
                for constant in of_register(register, digits)
            ]


def of_register(register: Register, digits: int) -> list[Constant]:
    """The constants a register gives: its offset, and then its fields'."""
    constants = [
        Constant(
            register.name,
            register.what,
            hexadecimal(register.offset, digits),
        )
    ]
    if register.count > 1:
        constants.append(
            Constant(
                f"{register.name}_SIZE",
                None,
                hexadecimal(register.size, digits),
            )
        )
    if register.reset:
        constants.append(
            Constant(
                f"{register.name}_AT_RESET",
                None,
                hexadecimal(register.reset, register.width // 4),
            )
        )
    for field in register.fields:
        constants += of_field(field, register)
    return constants


def of_field(field: Field, register: Register) -> list[Constant]:
    """The constants a field of a register gives.

    A field that is the whole of its register has no bits to name: the
    register's own name is the field's, and what it can be told is named
    after the register.
    """
    if field.width == register.width:
        name = register.name
        constants: list[Constant] = []
    elif field.high == field.low:
        name = f"{register.name}_{field.name}"
        constants = [Constant(name, field.what, bit(field.low))]
    else:
        name = f"{register.name}_{field.name}"
        mask = ((1 << field.width) - 1) << field.low
        constants = [
            Constant(
                f"{name}_MASK",
                field.what,
                hexadecimal(mask, register.width // 4),
            ),
            Constant(f"{name}_SHIFT", None, number(field.low)),
        ]
    return constants + [
        Constant(f"{name}_{told.name}", told.what, number(told.value))
        for told in field.told
    ]


def hexadecimal(value: int, digits: int) -> Value:
    """A number written in hexadecimal, with at least `digits` digits."""
    return Value(f"0x{value:0{digits}X}U", f"0x{value:0{digits}X}")


def number(value: int) -> Value:
    """A number written in decimal."""
    return Value(f"{value}U", str(value))


def bit(position: int) -> Value:
    """The number with only the bit at `position` set."""
    return Value(f"(1U << {position}U)", f"1 << {position}")


def preamble(block: Block) -> list[str]:
    """What a generated file says of itself first, a paragraph at a time."""
    return [
        f"{block.title}: the registers.",
        *([] if block.what is None else [block.what]),
        f"Generated from {block.source} by tools/regs.py. Do not edit: "
        "change the register map and run `uv run python tools/lint.py "
        "--fix`.",
    ]


def c_header(block: Block) -> str:
    """The block's C header.

    It has nothing in it but `#define`, each of a number with `U` on it,
    so that C and C++ both take it and neither has anything to say about
    a sign.
    """
    guard = f"SOCPUPPET_REGS_{block.name.upper()}_H_"
    prefix = f"{block.name.upper()}_"
    lines = [
        "/*",
        *(
            f" * {line}".rstrip()
            for line in wrapped("\n\n".join(preamble(block)), COLUMNS - 3)
        ),
        " */",
        "",
        f"#ifndef {guard}",
        f"#define {guard}",
    ]
    for constants in paragraphs(block):
        # One register's names are lined up with each other, as
        # clang-format would have them (AlignConsecutiveMacros).
        width = max(len(constant.name) for constant in constants)
        lines.append("")
        for constant in constants:
            if constant.what is not None:
                lines += c_comment(constant.what)
            lines.append(
                f"#define {prefix}{constant.name:<{width}} {constant.value.c}"
            )
    lines += ["", f"#endif /* {guard} */", ""]
    return "\n".join(lines)


def python_module(block: Block) -> str:
    """The block's Python module: the header's names, less the block's own."""
    summary, *rest = preamble(block)
    lines = [f'"""{summary}', "", *wrapped("\n\n".join(rest), COLUMNS), '"""']
    for constants in paragraphs(block):
        lines.append("")
        for constant in constants:
            if constant.what is not None:
                lines += [
                    f"#: {line}" for line in wrapped(constant.what, COLUMNS - 3)
                ]
            lines.append(f"{constant.name} = {constant.value.python}")
    return "\n".join(lines) + "\n"


def register_table(block: Block) -> str:
    """The block's registers as a Markdown table, one row for each.

    An array of blocks of registers has a row, and then each register that
    is in one of them has its own, with its offset from the block's start.
    """
    digits = block.offset_digits
    rows = [row(register, digits) for register in block.registers]
    for array in block.arrays:
        rows.append(
            (
                f"`0x{array.offset:0{digits}X}`",
                f"`{array.name}[{array.count}]`",
                f"{array.count} blocks, `0x{array.stride:X}` bytes apart",
                array.what or "",
            )
        )
        rows += [
            row(register, digits, sign="+", inside=f"{array.name}.")
            for register in array.registers
        ]
    return generated.markdown_table(
        ("Offset", "Name", "Access", "What it is"), rows
    )


def row(
    register: Register, digits: int, *, sign: str = "", inside: str = ""
) -> tuple[str, str, str, str]:
    """A register's row: `inside` is the array it is in, if it is in one."""
    count = "" if register.count == 1 else f"[{register.count}]"
    return (
        f"`{sign}0x{register.offset:0{digits}X}`",
        f"`{inside}{register.name}{count}`",
        ", ".join(access(register.fields)),
        " ".join(sentences(register)),
    )


def access(fields: Sequence[Field]) -> list[str]:
    """What firmware may do to some fields between them, as a list of words."""
    return [
        word
        for word, may in (
            ("read", any(field.readable for field in fields)),
            ("write", any(field.writable for field in fields)),
        )
        if may
    ]


def sentences(register: Register) -> Iterator[str]:
    """Yield what a register's row says of it, a piece at a time.

    What the register is, what it holds at reset if that is not nothing,
    then each of its fields by its bits, and what each can be told by its
    number. A field says what firmware may do to
    it where that is not what the row says of the whole register.
    """
    if register.what is not None:
        yield register.what
    if register.reset:
        yield f"At reset: `0x{register.reset:0{register.width // 4}X}`."
    for field in register.fields:
        if field.width != register.width:
            bits = (
                f"Bit {field.low}"
                if field.high == field.low
                else f"Bits {field.high} to {field.low}"
            )
            yield named(
                f"{bits} `{field.name}`{its_own_access(field, register)}",
                field.what,
            )
        for told in field.told:
            yield named(f"{told.value} `{told.name}`", told.what)


def its_own_access(field: Field, register: Register) -> str:
    """What sets a field apart from its register, in brackets, or nothing."""
    if field.write_one_to_clear:
        return " (write one to clear)"
    if access([field]) != access(register.fields):
        return f" ({access([field])[0]} only)"
    return ""


def named(name: str, what: str | None) -> str:
    """A name and what it is, as a sentence, such as `Bit 0: It is done.`."""
    return f"{name}." if what is None else f"{name}: {what}"


def c_comment(text: str) -> list[str]:
    """A comment's lines: one line if it fits, and a block if it does not."""
    if len(text) <= COLUMNS - len("/*  */"):
        return [f"/* {text} */"]
    return ["/*", *(f" * {line}" for line in wrapped(text, COLUMNS - 3)), " */"]


def wrapped(text: str, width: int) -> list[str]:
    """Text as lines no longer than `width`, its paragraphs kept apart."""
    lines: list[str] = []
    for paragraph in text.split("\n\n"):
        lines += [*textwrap.wrap(paragraph, width), ""]
    return lines[:-1]


if __name__ == "__main__":
    sys.exit(main())
