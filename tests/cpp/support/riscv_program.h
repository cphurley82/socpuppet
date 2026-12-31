#ifndef TESTS_CPP_SUPPORT_RISCV_PROGRAM_H_
#define TESTS_CPP_SUPPORT_RISCV_PROGRAM_H_

#include <cstddef>
#include <cstdint>
#include <initializer_list>
#include <vector>

// Just enough of a RISC-V assembler to write a CPU test's program by hand,
// so that the tests need no toolchain. Every instruction here is in the
// base integer set and is encoded the same for 32 and 64 bits, but for the
// few that say otherwise.
namespace riscv {

using Word = std::uint32_t;
using Program = std::vector<Word>;

// Registers, by their number.
inline constexpr Word kZero = 0;
// Where a call leaves the address to return to.
inline constexpr Word kRa = 1;
inline constexpr Word kT0 = 5;
inline constexpr Word kT1 = 6;
inline constexpr Word kT2 = 7;
inline constexpr Word kT3 = 28;
inline constexpr Word kT4 = 29;
inline constexpr Word kT5 = 30;
inline constexpr Word kT6 = 31;

// A signed immediate, cut down to the low `bits` bits of its encoding.
constexpr Word Field(std::int32_t value, unsigned bits) {
  return static_cast<Word>(value) & ((Word{1} << bits) - 1);
}

// rd = upper20 << 12. (On a 64-bit core the result is sign-extended, so
// this reaches addresses below 0x8000'0000 only.)
constexpr Word Lui(Word rd, Word upper20) {
  return (upper20 << 12U) | (rd << 7U) | 0x37U;
}
// rd = the address of this instruction, plus upper20 << 12.
constexpr Word Auipc(Word rd, Word upper20) {
  return (upper20 << 12U) | (rd << 7U) | 0x17U;
}
constexpr Word Addi(Word rd, Word rs1, std::int32_t immediate) {
  return (Field(immediate, 12) << 20U) | (rs1 << 15U) | (rd << 7U) | 0x13U;
}
constexpr Word Li(Word rd, std::int32_t immediate) {
  return Addi(rd, kZero, immediate);
}
// rd = rs1 shifted right by `amount` bits, with zeros coming in at the top.
// Only an amount below 32 is encoded the same for both word sizes.
constexpr Word Srli(Word rd, Word rs1, Word amount) {
  return (amount << 20U) | (rs1 << 15U) | (5U << 12U) | (rd << 7U) | 0x13U;
}
// rd = rs1 shifted left by `amount` bits (fewer than 32, as for Srli).
constexpr Word Slli(Word rd, Word rs1, Word amount) {
  return (amount << 20U) | (rs1 << 15U) | (1U << 12U) | (rd << 7U) | 0x13U;
}
// Store the low byte of rs2 at offset(rs1).
constexpr Word Sb(Word rs2, Word rs1, std::int32_t offset) {
  const Word immediate = Field(offset, 12);
  return ((immediate >> 5U) << 25U) | (rs2 << 20U) | (rs1 << 15U) |
         ((immediate & 0x1FU) << 7U) | 0x23U;
}
// Store the low 32 bits of rs2 at offset(rs1).
constexpr Word Sw(Word rs2, Word rs1, std::int32_t offset) {
  return Sb(rs2, rs1, offset) | (2U << 12U);
}
// Branch to pc + offset if rs1 and rs2 differ.
constexpr Word Bne(Word rs1, Word rs2, std::int32_t offset) {
  const Word immediate = Field(offset, 13);
  return ((immediate >> 12U) << 31U) | (((immediate >> 5U) & 0x3FU) << 25U) |
         (rs2 << 20U) | (rs1 << 15U) | (1U << 12U) |
         (((immediate >> 1U) & 0xFU) << 8U) |
         (((immediate >> 11U) & 1U) << 7U) | 0x63U;
}
// Branch to pc + offset if rs1 is less than rs2, both taken as signed.
constexpr Word Blt(Word rs1, Word rs2, std::int32_t offset) {
  return (Bne(rs1, rs2, offset) & ~(Word{7} << 12U)) | (Word{4} << 12U);
}
// Store all 64 bits of rs2 at offset(rs1). Only a 64-bit core has it.
constexpr Word Sd(Word rs2, Word rs1, std::int32_t offset) {
  return Sb(rs2, rs1, offset) | (3U << 12U);
}
// Load the 32-bit word at offset(rs1) into rd.
constexpr Word Lw(Word rd, Word rs1, std::int32_t offset) {
  return (Field(offset, 12) << 20U) | (rs1 << 15U) | (2U << 12U) | (rd << 7U) |
         0x03U;
}
// Load all 64 bits at offset(rs1) into rd. Only a 64-bit core has it.
constexpr Word Ld(Word rd, Word rs1, std::int32_t offset) {
  return (Field(offset, 12) << 20U) | (rs1 << 15U) | (3U << 12U) | (rd << 7U) |
         0x03U;
}
// rd = rs1 - rs2.
constexpr Word Sub(Word rd, Word rs1, Word rs2) {
  return 0x4000'0033U | (rs2 << 20U) | (rs1 << 15U) | (rd << 7U);
}
// Jump to rs1 + offset, leaving the return address in rd.
constexpr Word Jalr(Word rd, Word rs1, std::int32_t offset) {
  return (Field(offset, 12) << 20U) | (rs1 << 15U) | (rd << 7U) | 0x67U;
}
// Jump to pc + offset, leaving the return address in rd.
constexpr Word Jal(Word rd, std::int32_t offset) {
  const Word immediate = Field(offset, 21);
  return ((immediate >> 20U) << 31U) | (((immediate >> 1U) & 0x3FFU) << 21U) |
         (((immediate >> 11U) & 1U) << 20U) |
         (((immediate >> 12U) & 0xFFU) << 12U) | (rd << 7U) | 0x6FU;
}
// Set, in a control and status register, the bits that are set in rs1.
constexpr Word Csrs(Word csr, Word rs1) {
  return (csr << 20U) | (rs1 << 15U) | (2U << 12U) | 0x73U;
}
// rd = a control and status register.
constexpr Word Csrr(Word rd, Word csr) {
  return (csr << 20U) | (2U << 12U) | (rd << 7U) | 0x73U;
}
// rd = a control and status register, which is then written with rs1.
constexpr Word Csrrw(Word rd, Word csr, Word rs1) {
  return (csr << 20U) | (rs1 << 15U) | (1U << 12U) | (rd << 7U) | 0x73U;
}
// Clear, in a control and status register, the bits that are set in rs1.
constexpr Word Csrc(Word csr, Word rs1) {
  return (csr << 20U) | (rs1 << 15U) | (3U << 12U) | 0x73U;
}
// Write rs1 to a control and status register.
constexpr Word Csrw(Word csr, Word rs1) {
  return (csr << 20U) | (rs1 << 15U) | (1U << 12U) | 0x73U;
}
// Floating-point register `rd` = the 64 bits of integer register rs1, as
// they are. Only a 64-bit core with double-precision floating point (the D
// extension) has it.
constexpr Word FmvDX(Word rd, Word rs1) {
  return 0xF200'0053 | (rs1 << 15U) | (rd << 7U);
}
// Integer register `rd` = the 64 bits of floating-point register rs1, as
// they are. For the same cores as FmvDX.
constexpr Word FmvXD(Word rd, Word rs1) {
  return 0xE200'0053 | (rs1 << 15U) | (rd << 7U);
}
// Load the double at offset(rs1) into floating-point register `rd`.
constexpr Word Fld(Word rd, Word rs1, std::int32_t offset) {
  return (Field(offset, 12) << 20U) | (rs1 << 15U) | (3U << 12U) | (rd << 7U) |
         0x07U;
}
// Floating-point register `rd` = rs1 + rs2, as doubles, rounded the way the
// floating-point control register says.
constexpr Word FaddD(Word rd, Word rs1, Word rs2) {
  return (Word{1} << 25U) | (rs2 << 20U) | (rs1 << 15U) | (7U << 12U) |
         (rd << 7U) | 0x53U;
}
// Load the single at offset(rs1) into floating-point register `rd`, and
// store the single in floating-point register rs2 at offset(rs1).
constexpr Word Flw(Word rd, Word rs1, std::int32_t offset) {
  return (Field(offset, 12) << 20U) | (rs1 << 15U) | (2U << 12U) | (rd << 7U) |
         0x07U;
}
constexpr Word Fsw(Word rs2, Word rs1, std::int32_t offset) {
  return (Sw(rs2, rs1, offset) & ~Word{0x7F}) | 0x27U;
}
// Floating-point register `rd` = the low 32 bits of integer register rs1,
// as they are, and the other way about, with the sign carried up.
constexpr Word FmvWX(Word rd, Word rs1) {
  return 0xF000'0053 | (rs1 << 15U) | (rd << 7U);
}
constexpr Word FmvXW(Word rd, Word rs1) {
  return 0xE000'0053 | (rs1 << 15U) | (rd << 7U);
}
// Store the double in floating-point register rs2 at offset(rs1).
constexpr Word Fsd(Word rs2, Word rs1, std::int32_t offset) {
  return (Sd(rs2, rs1, offset) & ~Word{0x7F}) | 0x27U;
}
// Floating-point register `rd` = rs1 * rs2 + rs3, as doubles, in one
// rounding.
constexpr Word FmaddD(Word rd, Word rs1, Word rs2, Word rs3) {
  return (rs3 << 27U) | (Word{1} << 25U) | (rs2 << 20U) | (rs1 << 15U) |
         (7U << 12U) | (rd << 7U) | 0x43U;
}
// Two compressed instructions in one word, of which the second does
// nothing. The first is a load of the double at the address in x8 into
// floating-point register 8, the store of it back there, or the same two
// for floating-point register 0 and the address in the stack pointer.
inline constexpr Word kCompressedFldThenNop = 0x0001'2000;
inline constexpr Word kCompressedFsdThenNop = 0x0001'A000;
inline constexpr Word kCompressedFldspThenNop = 0x0001'2002;
inline constexpr Word kCompressedFsdspThenNop = 0x0001'A002;
// The floating-point control register: how to round, and which exceptions
// have happened.
inline constexpr Word kFcsr = 0x003;
// The atomic instructions, which read a word of memory and write it as
// one act. `width` is 2 for a word of 32 bits and 3 for one of 64.
constexpr Word Atomic(Word which, Word width, Word rd, Word rs1, Word rs2) {
  return (which << 27U) | (rs2 << 20U) | (rs1 << 15U) | (width << 12U) |
         (rd << 7U) | 0x2FU;
}
// 🎓 A pair that makes a read and a later write one act: rd = the 64 bits
// at the address in rs1, which the hart then holds a reservation on. And
// the store of rs2 there, which is made only if the reservation is still
// held, with rd = 0 if it was and 1 if it was not. Either way the
// reservation is gone afterwards.
constexpr Word LrD(Word rd, Word rs1) { return Atomic(0b00010, 3, rd, rs1, 0); }
constexpr Word ScD(Word rd, Word rs1, Word rs2) {
  return Atomic(0b00011, 3, rd, rs1, rs2);
}
// And four that do it in one instruction: rd = what is at the address in
// rs1, where there is then rs2, or the sum of the two, or the bits of
// either (in a word of 32 bits), or the greater of the two as signed
// numbers.
constexpr Word AmoswapD(Word rd, Word rs1, Word rs2) {
  return Atomic(0b00001, 3, rd, rs1, rs2);
}
constexpr Word AmoaddD(Word rd, Word rs1, Word rs2) {
  return Atomic(0b00000, 3, rd, rs1, rs2);
}
constexpr Word AmoaddW(Word rd, Word rs1, Word rs2) {
  return Atomic(0b00000, 2, rd, rs1, rs2);
}
constexpr Word AmoorW(Word rd, Word rs1, Word rs2) {
  return Atomic(0b01000, 2, rd, rs1, rs2);
}
constexpr Word AmomaxD(Word rd, Word rs1, Word rs2) {
  return Atomic(0b10100, 3, rd, rs1, rs2);
}
// The control and status register that says which interrupts are enabled,
// and its bits for the machine timer and machine external interrupts.
inline constexpr Word kMie = 0x304;
inline constexpr Word kMachineTimerInterrupt = 7;
inline constexpr Word kMachineExternalInterrupt = 11;
// The register that says which interrupts are pending, a bit each as in
// `mie`.
inline constexpr Word kMip = 0x344;
// The status register, and its bit that switches interrupts on as a whole.
inline constexpr Word kMstatus = 0x300;
inline constexpr Word kInterruptsOn = 3;
// The low bit of its two-bit field that says what state the floating-point
// registers are in. While the field is zero, as after reset, they are
// switched off and a floating-point instruction is an illegal one.
inline constexpr Word kFloatingPointOn = 13;
// The field's four values. Off, and then three that are on: as they were
// first set up, as a kernel last saved them, and changed since. A kernel
// saves a program's registers when it stops running it only if they are
// dirty, and marks them clean when it has.
inline constexpr Word kFloatingPointOff = 0;
inline constexpr Word kFloatingPointInitial = 1;
inline constexpr Word kFloatingPointClean = 2;
inline constexpr Word kFloatingPointDirty = 3;
constexpr Word FloatingPointStateIn(std::uint64_t status) {
  return static_cast<Word>(status >> kFloatingPointOn) & 3U;
}
// The status register's top bit, which says in one place that some state
// of the kind is dirty.
constexpr bool SomeStateIsDirtyIn(std::uint64_t status) {
  return (status >> 63U) != 0;
}
// The two instructions that set, in the register numbered `csr`, the bits
// that are set in `bits`, which are among bits 12 to 31. They use `scratch`.
inline Program SetBits(Word csr, std::uint64_t bits, Word scratch) {
  return {Lui(scratch, static_cast<Word>(bits >> 12U)), Csrs(csr, scratch)};
}
// The instructions that set the field to `state`, in the register numbered
// `csr`, `mstatus` or `sstatus`, from zero. They use t0.
inline Program SetFloatingPointState(Word csr, Word state) {
  return SetBits(csr, std::uint64_t{state} << kFloatingPointOn, kT0);
}
// And the ones that mark dirty state clean: dirty is both bits of the
// field, and clean the upper one. They use t0.
inline Program MarkDirtyFloatingPointStateClean(Word csr) {
  return {Lui(kT0, 1U << (kFloatingPointOn - 12)), Csrc(csr, kT0)};
}
// Its two-bit field that says which mode `mret` returns to, by the place
// of its low bit: 1 there is supervisor mode, and 3 is machine mode.
inline constexpr Word kPreviousMode = 11;
// Two bits a monitor sets for the modes below it, by their place in the
// status register. TSR has `sret` trap in supervisor mode, which is how a
// monitor runs an operating system that thinks it is alone. MPRV has
// machine mode's own loads and stores made as the mode it came from would
// make them, which is how a monitor reads a program's memory.
inline constexpr Word kTrapSret = 22;
inline constexpr Word kModifyPrivilege = 17;
// And two more of a monitor's: TVM has supervisor mode trap when it writes
// `satp` or executes `sfence.vma`, and TW when it sleeps.
inline constexpr Word kTrapVirtualMemory = 20;
inline constexpr Word kTimeoutWait = 21;
// Machine mode's two instructions that set the bit of the status register
// at `place`, which is 12 or above. They use t1.
inline Program SetInMstatus(Word place) {
  return SetBits(kMstatus, std::uint64_t{1} << place, kT1);
}
// Its bit that switches interrupts on for supervisor mode.
inline constexpr Word kSupervisorInterruptsOn = 1;
// The register a hart reads the machine timer's count from, read-only.
inline constexpr Word kTime = 0xC01;
// The two counters beside it: of clock cycles, and of instructions.
inline constexpr Word kCycle = 0xC00;
inline constexpr Word kInstret = 0xC02;
// The registers that say who may read those three, a bit for each in the
// order of their numbers. Machine mode's says whether the modes below it
// may, and supervisor mode's whether user mode may as well.
inline constexpr Word kMcounteren = 0x306;
inline constexpr Word kScounteren = 0x106;
inline constexpr Word kMayReadCycle = 1U << 0U;
inline constexpr Word kMayReadTime = 1U << 1U;
inline constexpr Word kMayReadInstret = 1U << 2U;
// The three modes, as the status register's field for the mode to return
// to numbers them.
inline constexpr Word kUserMode = 0;
inline constexpr Word kSupervisorMode = 1;
inline constexpr Word kMachineMode = 3;
// The upper half of the count, which a 32-bit hart has in a register of
// its own.
inline constexpr Word kTimeh = 0xC81;
// The register that holds the address a trap jumps to, and the one that
// says why the trap was taken: 2 for an illegal instruction.
inline constexpr Word kMtvec = 0x305;
inline constexpr Word kMcause = 0x342;
inline constexpr Word kIllegalInstruction = 2;
// A hart's way to the registers of its IMSIC's interrupt file for machine
// mode: firmware writes the number of one to `miselect` and then finds it
// at `mireg`. And the register a handler claims through: a read is the
// identity to see to, in bits 26 to 16, and a write takes it.
inline constexpr Word kMiselect = 0x350;
inline constexpr Word kMireg = 0x351;
inline constexpr Word kMtopei = 0x35C;
// The same three for the file that is supervisor mode's.
inline constexpr Word kSiselect = 0x150;
inline constexpr Word kSireg = 0x151;
inline constexpr Word kStopei = 0x15C;
// The registers that say which interrupt a mode would take next: the
// highest-priority one that is pending and enabled and that is that mode's
// to take, its number in bits 27 to 16, or zero for none.
inline constexpr Word kMtopi = 0xFB0;
inline constexpr Word kStopi = 0xDB0;
inline constexpr Word kTopInterruptShift = 16;
// Two of a file's registers, by the numbers they are selected with:
// whether the file may interrupt at all, and which identities firmware
// wants to hear of, a bit each.
inline constexpr Word kEidelivery = 0x70;
inline constexpr Word kEie0 = 0xC0;
// The register that holds the address `mret` returns to.
inline constexpr Word kMepc = 0x341;
// The register that says which interrupts are handed down to supervisor
// mode, and the bit, there and among the enables, of the supervisor
// external interrupt.
inline constexpr Word kMideleg = 0x303;
inline constexpr Word kSupervisorExternalInterrupt = 9;
// The bit of the supervisor software interrupt, which software asks for.
inline constexpr Word kSupervisorSoftwareInterrupt = 1;
// The bit of the supervisor timer interrupt.
inline constexpr Word kSupervisorTimerInterrupt = 5;
// Supervisor mode's own view of the interrupt enables, and the register
// that holds the address a trap taken in supervisor mode jumps to.
inline constexpr Word kSie = 0x104;
inline constexpr Word kStvec = 0x105;
// And its view of which interrupts are pending.
inline constexpr Word kSip = 0x144;
// The supervisor's own timer compare, which only a hart with Sstc has.
inline constexpr Word kStimecmp = 0x14D;
// Supervisor mode's view of the status register, and two of its bits, by
// their place in the upper twenty that `lui` sets: SUM lets supervisor
// mode use user mode's pages, and MXR lets a load read a page that may
// otherwise only be executed.
inline constexpr Word kSstatus = 0x100;
inline constexpr Word kSupervisorUserMemoryInUpper20 = 1U << (18U - 12U);
inline constexpr Word kMakeExecutableReadableInUpper20 = 1U << (19U - 12U);
// The register that says which exceptions are handed down to supervisor
// mode, a bit for each cause, and the three causes that are page faults:
// of an instruction fetch, of a load and of a store.
inline constexpr Word kMedeleg = 0x302;
inline constexpr Word kInstructionPageFault = 12;
inline constexpr Word kLoadPageFault = 13;
inline constexpr Word kStorePageFault = 15;
// Supervisor mode's own why and where of a trap: the cause, and for a
// fault the address that could not be used. And machine mode's where.
inline constexpr Word kScause = 0x142;
inline constexpr Word kStval = 0x143;
inline constexpr Word kMtval = 0x343;
// Two causes that are not page faults: a load, and a store, at an address
// that is not a multiple of what is loaded or stored.
inline constexpr Word kMisalignedLoad = 4;
inline constexpr Word kMisalignedStore = 6;
// The register that turns paging on: which kind of page table, in its top
// four bits, and the number of the page the first table is in. 8 is Sv39,
// tables of three levels that translate an address of 39 bits, and 9 and
// 10 are Sv48 and Sv57, of four levels and five.
inline constexpr Word kSatp = 0x180;
constexpr std::uint64_t Satp(std::uint64_t kind, std::uint64_t root_table) {
  return (kind << 60U) | (root_table >> 12U);
}
constexpr std::uint64_t SatpForSv39(std::uint64_t root_table) {
  return Satp(8, root_table);
}
// Its sixteen bits between those two, for an address-space identifier.
inline constexpr std::uint64_t kSatpIdentifier = std::uint64_t{0xFFFF} << 44U;
// An entry of a page table: the number of the page it leads to, ten bits
// up, over bits that say what the entry is. Valid alone is a pointer to
// the next table down. With any of read, write and execute it is a page,
// and those say what may be done there. Accessed and dirty say whether
// the page has been used at all and whether it has been written.
inline constexpr std::uint64_t kPteValid = 0x01;
inline constexpr std::uint64_t kPteRead = 0x02;
inline constexpr std::uint64_t kPteWrite = 0x04;
inline constexpr std::uint64_t kPteExecute = 0x08;
// A page of user mode's, which supervisor mode may not use unless it says
// it means to.
inline constexpr std::uint64_t kPteUser = 0x10;
inline constexpr std::uint64_t kPteAccessed = 0x40;
inline constexpr std::uint64_t kPteDirty = 0x80;
constexpr std::uint64_t PageTableEntry(std::uint64_t leads_to,
                                       std::uint64_t bits) {
  return ((leads_to >> 12U) << 10U) | bits;
}
// Have the hart forget every translation it has kept, so that the next
// use of an address walks the page tables again. A kernel executes it
// after it has changed an entry.
inline constexpr Word kSfenceVma = 0x1200'0073;
// Ask the mode above for something: a system call, from a program to its
// operating system.
inline constexpr Word kEcall = 0x0000'0073;
// Why a trap was taken when it was one of those from user mode, from
// supervisor mode and from machine mode.
inline constexpr Word kEcallFromUserMode = 8;
inline constexpr Word kEcallFromSupervisorMode = 9;
inline constexpr Word kEcallFromMachineMode = 11;
// The register that holds the address `sret` returns to, and the bit of
// the status register that says which mode that is: set for supervisor
// mode, clear for user mode.
inline constexpr Word kSepc = 0x141;
inline constexpr Word kSupervisorPreviousMode = 8;
// Return from a call, in the two bytes a compressed instruction takes.
inline constexpr std::uint16_t kCompressedRet = 0x8082;
// Return from a trap handler to where the trap was taken.
inline constexpr Word kMret = 0x3020'0073;
// The same, from a handler in supervisor mode.
inline constexpr Word kSret = 0x1020'0073;
// Wait for an interrupt.
inline constexpr Word kWfi = 0x1050'0073;
// Make what was written to memory what is fetched from it from now on.
inline constexpr Word kFenceI = 0x0000'100F;

// How far past its first instruction a program leaves its result.
inline constexpr std::int32_t kResultOffset = 0x200;

// Sleep for ever: wait for an interrupt, and if one comes, wait again.
inline void AppendSleepForEver(Program& program) {
  program.push_back(kWfi);
  program.push_back(Jal(kZero, -4));
}

// A program put together an instruction at a time, which can have 64-bit
// constants in it.
//
// 🎓 `lui` and `addi` make a constant of 32 bits, with its sign carried up
// into the rest of a 64-bit register, which is no way to an address in the
// upper half of memory or to a page-table entry. What a compiler does
// instead is keep such constants as data after the code, in a **literal
// pool**, and load one by its distance from the instruction that wants it.
// That works wherever the program runs, which matters here: a program that
// turns paging on runs at two addresses, the one it was loaded at and the
// one its pages say.
class Assembler {
 public:
  // Which constant of the pool, for Set.
  using Constant = std::size_t;

  void Emit(Word instruction) { code_.push_back(instruction); }
  void Emit(std::initializer_list<Word> instructions) {
    code_.insert(code_.end(), instructions);
  }
  void Emit(const Program& instructions) {
    code_.insert(code_.end(), instructions.begin(), instructions.end());
  }

  // How far the next instruction is from the first, in bytes.
  std::uint64_t Here() const { return code_.size() * 4; }

  // rd = `value`, loaded from the pool. A value that is not known yet, the
  // address of code further down, is given later with Set.
  Constant Load(Word rd, std::uint64_t value = 0) {
    loads_.push_back({.at = code_.size(), .rd = rd, .of = pool_.size()});
    // rd = the address of this instruction, then what is `offset` past it,
    // which Assemble fills in when it knows where the pool starts.
    code_.push_back(Auipc(rd, 0));
    code_.push_back(0);
    pool_.push_back(value);
    return pool_.size() - 1;
  }
  void Set(Constant constant, std::uint64_t value) { pool_[constant] = value; }

  // The program: the code, and then the pool, on a boundary of eight bytes
  // from the first instruction, since a load of eight bytes from anywhere
  // else traps. So the program has to be loaded at such a boundary too.
  Program Assemble() const {
    Program program = code_;
    if (program.size() % 2 != 0) program.push_back(0);
    const std::size_t pool_at = program.size();
    for (const Loaded& load : loads_) {
      const std::size_t words_ahead = pool_at + (2 * load.of) - load.at;
      program[load.at + 1] =
          Ld(load.rd, load.rd, static_cast<std::int32_t>(words_ahead * 4));
    }
    for (const std::uint64_t value : pool_) {
      program.push_back(static_cast<Word>(value));
      program.push_back(static_cast<Word>(value >> 32U));
    }
    return program;
  }

 private:
  struct Loaded {
    // Which word of the code the load starts at.
    std::size_t at;
    Word rd;
    Constant of;
  };

  Program code_;
  std::vector<Loaded> loads_;
  std::vector<std::uint64_t> pool_;
};

inline void AppendSleepForEver(Assembler& program) {
  program.Emit({kWfi, Jal(kZero, -4)});
}

// A program that, in machine mode with interrupts off, hands down the
// interrupts `handed_down` has a bit for in `mideleg`, enables those
// `enabled` has in `mie`, and sets those `pending` has pending in `mip`,
// which for a program are the supervisor's three. Each is below 2048. It
// then stores what `mtopi` reads as the first word of its result and what
// `stopi` reads as the second, and sleeps. A read that traps has machine
// mode's handler store the cause with one added as the third word, which
// is zero when nothing trapped, and sleep.
inline Program StoreTheTopInterrupts(Word handed_down, Word enabled,
                                     Word pending) {
  Program program{
      Auipc(kT3, 0),
      Auipc(kT1, 0),
      0,  // addi t1, t1, to the handler: below, once it is known
      Csrw(kMtvec, kT1),
      Li(kT1, static_cast<std::int32_t>(handed_down)),
      Csrw(kMideleg, kT1),
      Li(kT1, static_cast<std::int32_t>(enabled)),
      Csrw(kMie, kT1),
      Li(kT1, static_cast<std::int32_t>(pending)),
      Csrs(kMip, kT1),
      Csrr(kT0, kMtopi),
      Sw(kT0, kT3, kResultOffset),
      Csrr(kT0, kStopi),
      Sw(kT0, kT3, kResultOffset + 4),
  };
  AppendSleepForEver(program);
  const auto handler_is = static_cast<std::int32_t>((program.size() - 1) * 4);
  program[2] = Addi(kT1, kT1, handler_is);
  program.insert(program.end(), {
                                    Csrr(kT1, kMcause),
                                    Addi(kT1, kT1, 1),
                                    Sw(kT1, kT3, kResultOffset + 8),
                                });
  AppendSleepForEver(program);
  return program;
}

// A program that stores `value` as its result and then sleeps. It finds the
// place for the result from its own address, so it runs wherever it is
// loaded.
inline Program StoreByteThenSleep(std::uint8_t value) {
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Li(kT1, value));
  program.push_back(Sb(kT1, kT0, kResultOffset));
  AppendSleepForEver(program);
  return program;
}

// A program that counts how many times it has been started, in its result
// word, and then spins or sleeps for ever. It only ever stops by being
// reset, and what was in memory before a reset is still there after it, so
// the count is the number of times the CPU came out of reset.
//
// The first time, it first writes a one to the word at `ask_at` if that is
// not zero (`ask_at` is as `address` is for StoreWordThenSleep): a program
// that asks for its own reset.
inline Program CountStartsThen(bool sleep, std::uint64_t ask_at = 0) {
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Lw(kT1, kT0, kResultOffset));
  program.push_back(Addi(kT1, kT1, 1));
  program.push_back(Sw(kT1, kT0, kResultOffset));
  if (ask_at != 0) {
    const auto page = static_cast<Word>(ask_at >> 12U);
    const auto within = static_cast<std::int32_t>(ask_at & 0xFFFU);
    program.push_back(Li(kT2, 1));
    // Past the three instructions that ask, to where the waiting starts.
    program.push_back(Bne(kT1, kT2, 4 * 4));
    program.push_back(Lui(kT0, page));
    program.push_back(Li(kT1, 1));
    program.push_back(Sw(kT1, kT0, within));
  }
  if (sleep) {
    AppendSleepForEver(program);
  } else {
    program.push_back(Jal(kZero, 0));
  }
  return program;
}

// A program that, the first time it runs, writes ones to the word at
// `address` for ever, and once it has been reset only sleeps (`address` is
// as for StoreWordThenSleep). Nearly every instruction is a store, so at
// whatever moment the CPU is stopped, it was about to make one.
inline Program StoreForEverUntilResetThenSleep(std::uint64_t address) {
  constexpr std::int32_t kStores = 32;
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Lw(kT1, kT0, kResultOffset));
  program.push_back(Li(kT2, 1));
  program.push_back(Sw(kT2, kT0, kResultOffset));
  program.push_back(Lui(kT0, static_cast<Word>(address >> 12U)));
  // Not the first time: past the stores and the jump back to them.
  program.push_back(Bne(kT1, kZero, (kStores + 2) * 4));
  for (std::int32_t store = 0; store < kStores; ++store) {
    program.push_back(
        Sw(kT2, kT0, static_cast<std::int32_t>(address & 0xFFFU)));
  }
  program.push_back(Jal(kZero, -kStores * 4));
  AppendSleepForEver(program);
  return program;
}

// A program that switches floating point on, moves `value` into a
// floating-point register and back out, stores what came out as its result
// and sleeps. On a core with no floating point the move is an illegal
// instruction, and nothing is stored.
inline Program MoveByteThroughAFloatingPointRegisterThenSleep(
    std::uint8_t value) {
  constexpr Word kFt0 = 0;
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kFloatingPointOn));
  program.push_back(Csrs(kMstatus, kT1));
  program.push_back(Li(kT1, value));
  program.push_back(FmvDX(kFt0, kT1));
  program.push_back(FmvXD(kT2, kFt0));
  program.push_back(Sb(kT2, kT0, kResultOffset));
  AppendSleepForEver(program);
  return program;
}

// A program that fills a register with ones, shifts it right by `amount`
// bits (fewer than 32), stores the low byte of what is left as its result,
// and sleeps.
inline Program StoreAllOnesShiftedRightThenSleep(Word amount) {
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Li(kT1, -1));
  program.push_back(Srli(kT1, kT1, amount));
  program.push_back(Sb(kT1, kT0, kResultOffset));
  AppendSleepForEver(program);
  return program;
}

// A program that stores a word at `address` (a multiple of 4096 below
// 0x8000'0000), `times` times over, and then sleeps.
inline Program StoreWordThenSleep(std::uint64_t address, int times = 1) {
  Program program;
  program.push_back(Lui(kT0, static_cast<Word>(address >> 12U)));
  for (int count = 0; count < times; ++count) {
    program.push_back(Sw(kZero, kT0, 0));
  }
  AppendSleepForEver(program);
  return program;
}

// A program that sleeps until the external interrupt line is high, then
// stores a word at `address` (as for StoreWordThenSleep) and sleeps again.
//
// It enables the interrupt but leaves interrupts as a whole switched off,
// which is how they are after reset. In that state `wfi` still wakes up for
// the interrupt, and the program carries on from the next instruction with
// no trap taken.
inline Program SleepUntilTheExternalInterruptThenStoreWord(
    std::uint64_t address) {
  Program program;
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineExternalInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(kWfi);
  program.push_back(Lui(kT0, static_cast<Word>(address >> 12U)));
  program.push_back(Sw(kZero, kT0, 0));
  AppendSleepForEver(program);
  return program;
}

// A program that sleeps until the line of `interrupt` is high, clears that
// interrupt's bit in `mip`, sleeps again, and stores a one as its result
// when it wakes.
//
// Zephyr clears the bit the same way, on its way into every handler. This
// program leaves interrupts as a whole switched off, as
// SleepUntilTheExternalInterruptThenStoreWord does, so no trap is taken and
// nothing quiets whatever holds the line high.
inline Program SleepClearTheInterruptInMipAndSleepAgainThenStoreOne(
    Word interrupt) {
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, interrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(kWfi);
  program.push_back(Csrc(kMip, kT1));
  program.push_back(kWfi);
  program.push_back(Li(kT1, 1));
  program.push_back(Sw(kT1, kT0, kResultOffset));
  AppendSleepForEver(program);
  return program;
}

// A program that has the external interrupt arrive at a load, and stores
// what the load got as its result.
//
// It enables the interrupt, sleeps with interrupts as a whole switched off
// until the line is high, and then switches them on. So the interrupt
// arrives at the very next instruction, which loads the program's own
// first word: the load runs to its end, and then the trap is taken. Its
// handler quiets the device at `device` (an address as for
// StoreWordThenSleep) by writing to it, and returns to the store after the
// load.
inline Program TakeTheExternalInterruptAtALoadOfItsOwnFirstWord(
    std::uint64_t device) {
  Program program;
  program.push_back(Auipc(kT3, 0));
  // t2 = the address of the handler, worked out from where we are now.
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineExternalInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(kWfi);
  program.push_back(Li(kT1, 1U << kInterruptsOn));
  // What the load would leave untouched, if it did not happen.
  program.push_back(Li(kT0, 0));
  program.push_back(Csrs(kMstatus, kT1));
  program.push_back(Lw(kT0, kT3, 0));
  program.push_back(Sw(kT0, kT3, kResultOffset));
  AppendSleepForEver(program);

  const std::size_t handler_at = program.size();
  program.push_back(Lui(kT1, static_cast<Word>(device >> 12U)));
  program.push_back(Sw(kZero, kT1, 0));
  program.push_back(kMret);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

// A program that has the external interrupt pending at an `ecall`, on a
// hart with machine mode and nothing below it, as firmware calls its own
// kernel while a device is asking. It enables the interrupt, sleeps with
// interrupts as a whole switched off until the line is high, and switches
// them on with the instruction before the `ecall`.
//
// Its one handler tells the two apart by the sign of the cause. For the
// interrupt it quiets the device at `device` (an address as for
// StoreWordThenSleep) by writing to it. For the call it stores two words
// of the program's result, why it was entered, the cause with one added so
// that zero is never, and where it was to return to, and returns to the
// instruction after. The result's other two words are where the `ecall`
// is, and one, once the program has run on past it.
inline Program TakeAnInterruptAtAnEcallFromMachineMode(std::uint64_t device) {
  Program program;
  program.push_back(Auipc(kT3, 0));
  // t2 = the address of the handler, worked out from where we are now.
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineExternalInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(kWfi);
  program.push_back(Li(kT1, 1U << kInterruptsOn));
  // t0 = where the `ecall` is: four instructions on from here.
  program.push_back(Auipc(kT0, 0));
  program.push_back(Addi(kT0, kT0, 16));
  program.push_back(Sw(kT0, kT3, kResultOffset + 8));
  program.push_back(Csrs(kMstatus, kT1));
  program.push_back(kEcall);
  program.push_back(Li(kT0, 1));
  program.push_back(Sw(kT0, kT3, kResultOffset + 12));
  AppendSleepForEver(program);

  const std::size_t handler_at = program.size();
  program.push_back(Csrr(kT1, kMcause));
  // An interrupt's cause has its top bit set: past the call's part, which
  // is seven instructions.
  program.push_back(Blt(kT1, kZero, 8 * 4));
  program.push_back(Addi(kT1, kT1, 1));
  program.push_back(Sw(kT1, kT3, kResultOffset));
  program.push_back(Csrr(kT1, kMepc));
  program.push_back(Sw(kT1, kT3, kResultOffset + 4));
  program.push_back(Addi(kT1, kT1, 4));
  program.push_back(Csrw(kMepc, kT1));
  program.push_back(kMret);
  program.push_back(Lui(kT1, static_cast<Word>(device >> 12U)));
  program.push_back(Sw(kZero, kT1, 0));
  program.push_back(kMret);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

// A program that counts down from `iterations` (a multiple of 4096) and
// then sleeps. Each time round the loop is two instructions, and all it
// asks of the bus is to fetch them.
inline Program CountDownThenSleep(Word iterations) {
  Program program;
  program.push_back(Lui(kT2, iterations >> 12U));
  program.push_back(Addi(kT2, kT2, -1));
  program.push_back(Bne(kT2, kZero, -4));
  AppendSleepForEver(program);
  return program;
}

// Machine mode's instructions that allow user mode to read `time`, in both
// registers that have to, and drop to user mode at the instruction after
// them. They use t1, and run wherever they are put.
inline Program EnterUserModeAllowedToReadTime() {
  return {
      Li(kT1, kMayReadTime),
      Csrw(kMcounteren, kT1),
      Csrw(kScounteren, kT1),
      // The mode to return to is user mode: both bits clear.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      // To the instruction after the return, four on from here.
      Auipc(kT1, 0),
      Addi(kT1, kT1, 16),
      Csrw(kMepc, kT1),
      kMret,
  };
}

// A program that counts down from `iterations` (as for
// CountDownThenSleep), then reads the `time` register and, with its very
// next instruction, the low word of the machine timer's count where the
// timer has it on the bus, at `mtime` (an address below 0x8000'0000). It
// stores the two as its result, `time` first and the timer's own a word
// after, and sleeps. `first` is anything to execute before all that, which
// may use t1.
inline Program ReadTimeThenTheTimersOwnCountThenSleep(
    std::uint64_t mtime, Word iterations, const Program& first = {}) {
  // The address in two parts: what Lui can load, and what is left for the
  // load's offset, which is signed and of 12 bits.
  const Word upper = static_cast<Word>((mtime + 0x800) >> 12U);
  const auto lower =
      static_cast<std::int32_t>(mtime - (std::uint64_t{upper} << 12U));
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.insert(program.end(), first.begin(), first.end());
  program.push_back(Lui(kT3, upper));
  program.push_back(Lui(kT2, iterations >> 12U));
  program.push_back(Addi(kT2, kT2, -1));
  program.push_back(Bne(kT2, kZero, -4));
  program.push_back(Csrr(kT1, kTime));
  program.push_back(Lw(kT4, kT3, lower));
  program.push_back(Sw(kT1, kT0, kResultOffset));
  program.push_back(Sw(kT4, kT0, kResultOffset + 4));
  AppendSleepForEver(program);
  return program;
}

// A program that counts down from `iterations` (as for
// CountDownThenSleep), reads the low word of the machine timer's count at
// `mtime` (as for ReadTimeThenTheTimersOwnCountThenSleep), sets the timer's
// compare value at `mtimecmp` (a multiple of 4096 below 0x8000'0000), and
// reads the count again. It stores the two counts as its result, the
// earlier one first, and sleeps.
//
// It sets the compare value the way Zephyr does on a hart of `xlen` bits.
// One of 64 writes it whole. One of 32 writes it in three: the high word
// to all ones, so that no value in between can interrupt, then the low
// word, then the high word. The value is all ones, a time too far off to
// come.
inline Program ReadTheTimersCountEitherSideOfSettingItsCompareValueThenSleep(
    std::uint64_t mtime, std::uint64_t mtimecmp, Word iterations, int xlen) {
  const Word upper = static_cast<Word>((mtime + 0x800) >> 12U);
  const auto lower =
      static_cast<std::int32_t>(mtime - (std::uint64_t{upper} << 12U));
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Lui(kT3, upper));
  program.push_back(Lui(kT6, static_cast<Word>(mtimecmp >> 12U)));
  program.push_back(Li(kT1, -1));
  program.push_back(Lui(kT2, iterations >> 12U));
  program.push_back(Addi(kT2, kT2, -1));
  program.push_back(Bne(kT2, kZero, -4));
  program.push_back(Lw(kT4, kT3, lower));
  if (xlen == 64) {
    program.push_back(Sd(kT1, kT6, 0));
  } else {
    program.push_back(Sw(kT1, kT6, 4));
    program.push_back(Sw(kT1, kT6, 0));
    program.push_back(Sw(kT1, kT6, 4));
  }
  program.push_back(Lw(kT5, kT3, lower));
  program.push_back(Sw(kT4, kT0, kResultOffset));
  program.push_back(Sw(kT5, kT0, kResultOffset + 4));
  AppendSleepForEver(program);
  return program;
}

// A program for a 32-bit core that writes `value` to the upper half of
// the machine timer's count, where the timer has the count on the bus, at
// `mtime` (as for ReadTimeThenTheTimersOwnCountThenSleep), then reads its
// `timeh` register, stores what it read as its result, and sleeps.
inline Program WriteTheUpperHalfOfTheTimersCountThenStoreTimeh(
    std::uint64_t mtime, std::int32_t value) {
  const Word upper = static_cast<Word>((mtime + 0x800) >> 12U);
  const auto lower =
      static_cast<std::int32_t>(mtime - (std::uint64_t{upper} << 12U));
  Program program;
  program.push_back(Auipc(kT0, 0));
  program.push_back(Lui(kT3, upper));
  program.push_back(Li(kT1, value));
  program.push_back(Sw(kT1, kT3, lower + 4));
  program.push_back(Csrr(kT1, kTimeh));
  program.push_back(Sw(kT1, kT0, kResultOffset));
  AppendSleepForEver(program);
  return program;
}

// A program that takes interrupts. It enables the one numbered
// `interrupt` (a bit of the mie register), switches interrupts on, and
// sleeps. Its handler quiets the device at `device` (an address as for
// StoreWordThenSleep) by writing to it, and returns to sleep.
inline Program HandleInterruptsByWritingTo(std::uint64_t device,
                                           Word interrupt) {
  Program program;
  // t2 = the address of the handler, worked out from where we are now.
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, interrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(Li(kT1, 1U << kInterruptsOn));
  program.push_back(Csrs(kMstatus, kT1));
  AppendSleepForEver(program);

  const std::size_t handler_at = program.size();
  program.push_back(Lui(kT0, static_cast<Word>(device >> 12U)));
  program.push_back(Sw(kZero, kT0, 0));
  program.push_back(kMret);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

// A program that runs `body` in supervisor mode with `handler` as that
// mode's trap handler, as an operating system under a machine-mode monitor
// runs. In machine mode it hands the interrupt numbered `interrupt` down to
// supervisor mode, enables it, and drops to supervisor mode with interrupts
// on. Both parts find the program's own first address in t3, which is
// kResultOffset short of where a result goes.
inline Program InSupervisorMode(Word interrupt, const Program& body,
                                const Program& handler) {
  Program program;
  program.push_back(Auipc(kT3, 0));
  // t2 = the address of the handler, worked out from where we are now.
  const std::size_t handler_auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t handler_addi_at = program.size();
  program.push_back(0);  // filled in below
  program.push_back(Csrw(kStvec, kT2));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, interrupt));
  program.push_back(Csrs(kMideleg, kT1));
  program.push_back(Csrs(kSie, kT1));
  program.push_back(Li(kT1, 1U << kSupervisorInterruptsOn));
  program.push_back(Csrs(kMstatus, kT1));
  // The mode to return to is supervisor: clear both bits of the field,
  // then set it to 1.
  program.push_back(Li(kT1, 3));
  program.push_back(Slli(kT1, kT1, kPreviousMode));
  program.push_back(Csrc(kMstatus, kT1));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kPreviousMode));
  program.push_back(Csrs(kMstatus, kT1));
  // And where: the body below.
  const std::size_t body_auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t body_addi_at = program.size();
  program.push_back(0);  // filled in below
  program.push_back(Csrw(kMepc, kT2));
  program.push_back(kMret);

  const std::size_t body_at = program.size();
  program.insert(program.end(), body.begin(), body.end());
  const std::size_t handler_at = program.size();
  program.insert(program.end(), handler.begin(), handler.end());

  program[handler_addi_at] = Addi(
      kT2, kT2, static_cast<std::int32_t>((handler_at - handler_auipc_at) * 4));
  program[body_addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((body_at - body_auipc_at) * 4));
  return program;
}

// A program that takes interrupts that arrive as messages at an IMSIC, the
// way an operating system does. Through its hart's registers it switches
// the IMSIC's delivery on and has it listen for `identity` (below 64),
// enables the external interrupt and sleeps. Its handler claims the
// interrupt, which is all that quiets an IMSIC, and returns. It touches no
// memory, so that nothing but the claim gives the rest of the platform a
// turn before it returns. Each time it is woken, the program stores two
// words as its result: the identity the handler last claimed, and a word
// after it how many times the handler has run.
inline Program HandleMessagesThroughAnImsic(Word identity) {
  Program program;
  // t3 = where the result goes, and t4 = how many times the handler ran.
  program.push_back(Auipc(kT3, 0));
  program.push_back(Li(kT4, 0));
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  program.push_back(Li(kT1, kEidelivery));
  program.push_back(Csrw(kMiselect, kT1));
  program.push_back(Li(kT1, 1));
  program.push_back(Csrw(kMireg, kT1));
  program.push_back(Li(kT1, kEie0));
  program.push_back(Csrw(kMiselect, kT1));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, identity));
  program.push_back(Csrs(kMireg, kT1));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineExternalInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(Li(kT0, 0));
  program.push_back(Li(kT1, 1U << kInterruptsOn));
  program.push_back(Csrs(kMstatus, kT1));
  // Sleep, and each time something wakes the hart, store what the handler
  // left in t0 and t4. An interrupt is taken after the instruction it
  // arrives at, which is the one after the sleep, so that one does nothing.
  program.push_back(kWfi);
  program.push_back(Addi(kZero, kZero, 0));
  program.push_back(Sw(kT0, kT3, kResultOffset));
  program.push_back(Sw(kT4, kT3, kResultOffset + 4));
  program.push_back(Jal(kZero, -16));

  const std::size_t handler_at = program.size();
  program.push_back(Csrrw(kT0, kMtopei, kZero));
  program.push_back(Srli(kT0, kT0, 16));
  program.push_back(Addi(kT4, kT4, 1));
  program.push_back(kMret);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

// The same for an operating system in supervisor mode, with the IMSIC's
// file for that mode: it is switched on, listened to and claimed from
// through supervisor mode's three registers, and the interrupt is the
// supervisor external one, handed down to that mode and taken there.
inline Program HandleMessagesInSupervisorModeThroughAnImsic(Word identity) {
  Program listen_then_sleep{
      Li(kT1, kEidelivery),
      Csrw(kSiselect, kT1),
      Li(kT1, 1),
      Csrw(kSireg, kT1),
      Li(kT1, kEie0),
      Csrw(kSiselect, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, identity),
      Csrs(kSireg, kT1),
      // t0 = what the handler last claimed, and t4 = how many times it ran.
      Li(kT0, 0),
      Li(kT4, 0),
      // As HandleMessagesThroughAnImsic sleeps and stores.
      kWfi,
      Addi(kZero, kZero, 0),
      Sw(kT0, kT3, kResultOffset),
      Sw(kT4, kT3, kResultOffset + 4),
      Jal(kZero, -16),
  };
  return InSupervisorMode(kSupervisorExternalInterrupt, listen_then_sleep,
                          {
                              Csrrw(kT0, kStopei, kZero),
                              Srli(kT0, kT0, 16),
                              Addi(kT4, kT4, 1),
                              kSret,
                          });
}

// A program that, in machine mode, writes `for_machine_mode` to `miselect`
// and then `for_supervisor_mode` to `siselect` (each below 2048), and
// stores what the two then read as its result: `miselect`, and a word
// after it `siselect`. Then it sleeps.
inline Program SelectForMachineModeThenForSupervisorModeAndStoreBoth(
    Word for_machine_mode, Word for_supervisor_mode) {
  Program program{
      Auipc(kT3, 0),
      Li(kT1, static_cast<std::int32_t>(for_machine_mode)),
      Csrw(kMiselect, kT1),
      Li(kT1, static_cast<std::int32_t>(for_supervisor_mode)),
      Csrw(kSiselect, kT1),
      Csrr(kT1, kMiselect),
      Sw(kT1, kT3, kResultOffset),
      Csrr(kT1, kSiselect),
      Sw(kT1, kT3, kResultOffset + 4),
  };
  AppendSleepForEver(program);
  return program;
}

// Where things are for a program that runs under paging, which it cannot
// work out from its own address as the others do: it runs at two.
struct Pages {
  // The physical address of the first page table.
  std::uint64_t root_table;
  // The virtual address the page the program is loaded in is mapped at.
  std::uint64_t code;
  // The virtual address of a page the program may write. Its result goes
  // there, in words of 64 bits.
  std::uint64_t result;
};

// Machine mode's part of a program that runs under paging: it turns Sv39
// on, with the tables `at` says, and drops to supervisor mode at whatever
// instruction comes after this, by that instruction's virtual address.
// 💡 No monitor does this: it hands over with paging off, and an operating
// system turns it on for itself. Machine mode's own addresses are never
// translated, so doing it here lets a program arrive at its virtual
// address with nothing mapped where it was loaded.
inline void AppendEnterSupervisorModeUnderPaging(Assembler& program,
                                                 const Pages& at) {
  program.Load(kT1, SatpForSv39(at.root_table));
  program.Emit({
      Csrw(kSatp, kT1),
      // The mode to return to is supervisor, as InSupervisorMode
      // sets it.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kPreviousMode),
      Csrs(kMstatus, kT1),
  });
  const Assembler::Constant entry = program.Load(kT1);
  program.Emit({Csrw(kMepc, kT1), kMret});
  program.Set(entry, at.code + program.Here());
}

// A program that runs under paging in supervisor mode, at its virtual
// address, and stores the address of one of its own instructions as its
// result. Then it sleeps.
inline Program StoreWhereItRunsInSupervisorModeUnderPaging(const Pages& at) {
  Assembler program;
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Emit(Auipc(kT1, 0));
  program.Load(kT2, at.result);
  program.Emit(Sd(kT1, kT2, 0));
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that runs `instructions` in user mode, as an operating system
// runs a program, with the causes whose bits are set in `delegated` handed
// down to supervisor mode. Paging is off, so `at` is where the RAM has
// things. Its result is four words:
//   - why supervisor mode's handler was entered, the cause with one added
//     so that zero is never, and what `sstatus` read as there. That
//     handler returns to the instruction after the one that trapped.
//   - one, once user mode has executed every instruction and run on.
//   - why machine mode's handler was entered, with one added. That handler
//     sleeps.
// User mode cannot sleep, so its code ends going round and round.
inline Program RunInUserMode(const Pages& at, std::uint64_t delegated,
                             const Program& instructions) {
  Assembler program;
  const Assembler::Constant machine_handler = program.Load(kT1);
  program.Emit(Csrw(kMtvec, kT1));
  const Assembler::Constant supervisor_handler = program.Load(kT1);
  program.Emit(Csrw(kStvec, kT1));
  program.Load(kT1, delegated);
  program.Emit({
      Csrw(kMedeleg, kT1),
      // The mode to return to is user mode: both bits clear.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      // And the last trap to supervisor mode is said to have come
      // from supervisor mode, so that one from user mode has to
      // say otherwise.
      Li(kT1, 1U << kSupervisorPreviousMode),
      Csrs(kMstatus, kT1),
  });
  const Assembler::Constant users_code = program.Load(kT1);
  program.Emit({Csrw(kMepc, kT1), kMret});

  program.Set(users_code, at.code + program.Here());
  for (const Word instruction : instructions) program.Emit(instruction);
  program.Load(kT2, at.result);
  program.Emit(
      {Li(kT0, 1), Sd(kT0, kT2, 16), Addi(kZero, kZero, 0), Jal(kZero, -4)});

  program.Set(supervisor_handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kScause), Addi(kT1, kT1, 1)});
  program.Load(kT4, at.result);
  program.Emit({
      Sd(kT1, kT4, 0),
      Csrr(kT1, kSstatus),
      Sd(kT1, kT4, 8),
      Csrr(kT1, kSepc),
      Addi(kT1, kT1, 4),
      Csrw(kSepc, kT1),
      kSret,
  });

  program.Set(machine_handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kMcause), Addi(kT1, kT1, 1)});
  program.Load(kT4, at.result);
  program.Emit(Sd(kT1, kT4, 24));
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that has the supervisor external interrupt arrive at an
// `ecall` that supervisor mode makes, as a kernel calls the monitor under
// it while one of its own interrupts is pending. Paging is off, so `at` is
// where the RAM has things, and `device` is the address of the device
// that interrupts.
//
// In supervisor mode it enables the interrupt, sleeps with interrupts as a
// whole switched off until the line is high, and switches them on with the
// instruction before the `ecall`, so that the interrupt is pending when
// the `ecall` is executed. Which of the two a hart takes first is its own
// affair. Its result is four words:
//   - why machine mode's handler was entered, the cause with one added so
//     that zero is never, and where it was to return to. That handler
//     returns to the instruction after.
//   - where the `ecall` is.
//   - one, once supervisor mode has run on past the `ecall`.
// Supervisor mode's handler quiets the device by writing to it, and
// returns.
inline Program TakeAnInterruptAtAnEcallFromSupervisorMode(
    const Pages& at, std::uint64_t device) {
  Assembler program;
  const Assembler::Constant machine_handler = program.Load(kT1);
  program.Emit(Csrw(kMtvec, kT1));
  const Assembler::Constant supervisor_handler = program.Load(kT1);
  program.Emit({
      Csrw(kStvec, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kSupervisorExternalInterrupt),
      Csrs(kMideleg, kT1),
      Csrs(kSie, kT1),
      // The mode to return to is supervisor, as InSupervisorMode
      // sets it.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kPreviousMode),
      Csrs(kMstatus, kT1),
  });
  const Assembler::Constant supervisors_code = program.Load(kT1);
  program.Emit({Csrw(kMepc, kT1), kMret});

  program.Set(supervisors_code, at.code + program.Here());
  program.Load(kT2, at.result);
  const Assembler::Constant the_ecall = program.Load(kT0);
  program.Emit({
      Sd(kT0, kT2, 16),
      kWfi,
      Li(kT3, 1U << kSupervisorInterruptsOn),
      Csrs(kSstatus, kT3),
  });
  program.Set(the_ecall, at.code + program.Here());
  program.Emit({kEcall, Li(kT0, 1), Sd(kT0, kT2, 24)});
  AppendSleepForEver(program);

  program.Set(machine_handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kMcause), Addi(kT1, kT1, 1)});
  program.Load(kT4, at.result);
  program.Emit({
      Sd(kT1, kT4, 0),
      Csrr(kT1, kMepc),
      Sd(kT1, kT4, 8),
      Addi(kT1, kT1, 4),
      Csrw(kMepc, kT1),
      kMret,
  });

  program.Set(supervisor_handler, at.code + program.Here());
  program.Load(kT5, device);
  program.Emit({Sw(kZero, kT5, 0), kSret});
  return program.Assemble();
}

// A program that runs `supervisors_code` in supervisor mode, once machine
// mode has executed `machine_modes_setup`, which may use t1. Paging is
// off, so `at` is where the RAM has things. Its result is five words. Why
// machine mode's handler was entered, the cause with one added so that
// zero is never, and what `mstatus` read as there. A third that is
// supervisor mode's own to store, which finds the result's address in t2:
// Sd(rs2, kT2, 16). And how far past the first instruction of supervisor
// mode's code, in bytes, machine mode was to return to. And the address
// the trap says, which for a fault is the one that could not be used. The
// handler sleeps, and so does supervisor mode if its code runs to its end.
inline Program RunInSupervisorModeAfter(const Pages& at,
                                        const Program& machine_modes_setup,
                                        const Program& supervisors_code) {
  Assembler program;
  const Assembler::Constant machine_handler = program.Load(kT1);
  program.Emit({
      Csrw(kMtvec, kT1),
      // The mode to return to is supervisor, as InSupervisorMode
      // sets it.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kPreviousMode),
      Csrs(kMstatus, kT1),
  });
  for (const Word instruction : machine_modes_setup) program.Emit(instruction);
  const Assembler::Constant supervisor = program.Load(kT1);
  program.Emit({Csrw(kMepc, kT1), kMret});

  program.Set(supervisor, at.code + program.Here());
  program.Load(kT2, at.result);
  const std::uint64_t its_first_instruction = at.code + program.Here();
  for (const Word instruction : supervisors_code) program.Emit(instruction);
  AppendSleepForEver(program);

  program.Set(machine_handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kMcause), Addi(kT1, kT1, 1)});
  program.Load(kT4, at.result);
  program.Emit({Sd(kT1, kT4, 0), Csrr(kT1, kMstatus), Sd(kT1, kT4, 8)});
  program.Load(kT5, its_first_instruction);
  program.Emit({
      Csrr(kT1, kMepc),
      Sub(kT1, kT1, kT5),
      Sd(kT1, kT4, 24),
      Csrr(kT1, kMtval),
      Sd(kT1, kT4, 32),
  });
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that reads the counter numbered `counter` in `mode`, once
// machine mode has written `mcounteren` and `scounteren`. Paging is off,
// so `at` is where the RAM has things. Its result is two words: why
// machine mode's handler was entered, the cause with one added so that
// zero is never, and one, once the read has not trapped and the program
// has run on. The handler sleeps, and the program ends going round and
// round, since user mode cannot sleep.
inline Program ReadACounterIn(Word mode, const Pages& at, Word counter,
                              Word mcounteren, Word scounteren) {
  Assembler program;
  const Assembler::Constant machine_handler = program.Load(kT1);
  program.Emit({
      Csrw(kMtvec, kT1),
      Li(kT1, static_cast<std::int32_t>(mcounteren)),
      Csrw(kMcounteren, kT1),
      Li(kT1, static_cast<std::int32_t>(scounteren)),
      Csrw(kScounteren, kT1),
      // The mode to return to: clear both bits of the field, then set it.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      Li(kT1, static_cast<std::int32_t>(mode)),
      Slli(kT1, kT1, kPreviousMode),
      Csrs(kMstatus, kT1),
  });
  const Assembler::Constant below = program.Load(kT1);
  program.Emit({Csrw(kMepc, kT1), kMret});

  program.Set(below, at.code + program.Here());
  program.Emit(Csrr(kT0, counter));
  program.Load(kT2, at.result);
  program.Emit(
      {Li(kT0, 1), Sd(kT0, kT2, 8), Addi(kZero, kZero, 0), Jal(kZero, -4)});

  program.Set(machine_handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kMcause), Addi(kT1, kT1, 1)});
  program.Load(kT4, at.result);
  program.Emit(Sd(kT1, kT4, 0));
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that, in machine mode, writes `mcounteren` and `scounteren`
// (each with a value below 2048) and stores what the two then read as its
// result, at `result`. Then it sleeps.
inline Program StoreWhatTheCounterEnablesReadAsAfterWriting(
    Word mcounteren, Word scounteren, std::uint64_t result) {
  Assembler program;
  program.Load(kT2, result);
  program.Emit({
      Li(kT1, static_cast<std::int32_t>(mcounteren)),
      Csrw(kMcounteren, kT1),
      Li(kT1, static_cast<std::int32_t>(scounteren)),
      Csrw(kScounteren, kT1),
      Csrr(kT0, kMcounteren),
      Sd(kT0, kT2, 0),
      Csrr(kT0, kScounteren),
      Sd(kT0, kT2, 8),
  });
  AppendSleepForEver(program);
  return program.Assemble();
}

// An operating system for a program in user mode under paging, with
// system calls and page faults handed down to it. It sets its trap
// handler and returns to user mode at the virtual address `users_code`,
// where a test has put a program. Its handler stores two words as the
// result, why the trap was taken, the cause with one added so that zero is
// no trap at all, and the address the trap says, and then sleeps.
inline Program RunTheCodeAtAnAddressInUserModeUnderPaging(
    const Pages& at, std::uint64_t users_code) {
  Assembler program;
  program.Load(kT1, (std::uint64_t{1} << kEcallFromUserMode) |
                        (std::uint64_t{1} << kInstructionPageFault) |
                        (std::uint64_t{1} << kLoadPageFault) |
                        (std::uint64_t{1} << kStorePageFault));
  program.Emit(Csrw(kMedeleg, kT1));
  AppendEnterSupervisorModeUnderPaging(program, at);
  const Assembler::Constant handler = program.Load(kT1);
  program.Emit({
      Csrw(kStvec, kT1),
      // The mode to return to is user mode.
      Li(kT1, 1U << kSupervisorPreviousMode),
      Csrc(kSstatus, kT1),
  });
  program.Load(kT1, users_code);
  program.Emit({Csrw(kSepc, kT1), kSret});

  program.Set(handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kScause), Addi(kT1, kT1, 1)});
  program.Load(kT2, at.result);
  program.Emit({Sd(kT1, kT2, 0), Csrr(kT1, kStval), Sd(kT1, kT2, 8)});
  AppendSleepForEver(program);
  return program.Assemble();
}

// Two things for a program in user mode to do with an address: load the
// word there, and jump there.
inline Program LoadFrom(std::uint64_t address) {
  Assembler program;
  program.Load(kT1, address);
  program.Emit(Ld(kT0, kT1, 0));
  return program.Assemble();
}
inline Program JumpTo(std::uint64_t address) {
  Assembler program;
  program.Load(kT1, address);
  program.Emit(Jalr(kZero, kT1, 0));
  return program.Assemble();
}

// A program that, in supervisor mode under paging, with page faults handed
// down to that mode, puts `address` in t1 and executes `accesses`,
// instructions that use it and may use t0 as well. Its result is three
// words. Its trap handler stores two: why the trap was taken, the cause
// with one added so that zero is no trap at all, and the address the trap
// says. The third is one if every instruction was executed and none
// trapped. Either way it then sleeps.
inline Program StoreWhyAndWhereAccessesTrap(const Pages& at,
                                            std::uint64_t address,
                                            const Program& accesses) {
  Assembler program;
  program.Load(kT1, (std::uint64_t{1} << kInstructionPageFault) |
                        (std::uint64_t{1} << kLoadPageFault) |
                        (std::uint64_t{1} << kStorePageFault));
  program.Emit(Csrw(kMedeleg, kT1));
  AppendEnterSupervisorModeUnderPaging(program, at);
  const Assembler::Constant handler = program.Load(kT1);
  program.Emit(Csrw(kStvec, kT1));
  program.Load(kT1, address);
  for (const Word access : accesses) program.Emit(access);
  program.Load(kT2, at.result);
  program.Emit({Li(kT0, 1), Sd(kT0, kT2, 16)});
  AppendSleepForEver(program);

  program.Set(handler, at.code + program.Here());
  program.Emit({Csrr(kT1, kScause), Addi(kT1, kT1, 1)});
  program.Load(kT2, at.result);
  program.Emit({Sd(kT1, kT2, 0), Csrr(kT1, kStval), Sd(kT1, kT2, 8)});
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that, in supervisor mode under paging, changes a page-table
// entry it has just used, as a kernel does when it moves a page. It loads
// the word at `address`, writes `entry` to the place in a page table at
// the virtual address `entry_at`, executes `sfence.vma`, and loads the
// word at `address` again. Its result is the two words it loaded. Then it
// sleeps.
inline Program LoadChangeAnEntryAndLoadAgain(const Pages& at,
                                             std::uint64_t address,
                                             std::uint64_t entry_at,
                                             std::uint64_t entry) {
  Assembler program;
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Load(kT1, address);
  program.Load(kT2, at.result);
  program.Emit({Ld(kT0, kT1, 0), Sd(kT0, kT2, 0)});
  program.Load(kT0, entry);
  program.Load(kT3, entry_at);
  program.Emit({Sd(kT0, kT3, 0), kSfenceVma, Ld(kT0, kT1, 0), Sd(kT0, kT2, 8)});
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that has the supervisor external interrupt arrive, in
// supervisor mode under paging, at a load from `address`, a page that
// nothing has used yet, so that the hart has the page tables to walk for
// it. It stores what the load got as its result.
//
// As TakeTheExternalInterruptAtALoadOfItsOwnFirstWord does, it enables the
// interrupt, sleeps with interrupts as a whole switched off until the line
// is high, and then switches them on, so that the interrupt arrives at the
// very next instruction, which is the load. Its handler quiets the device
// at the virtual address `device` by writing to it, and returns to the
// store after the load.
inline Program TakeAnInterruptAtALoadThatWalksThePageTables(
    const Pages& at, std::uint64_t address, std::uint64_t device) {
  Assembler program;
  program.Emit({
      Li(kT1, 1),
      Slli(kT1, kT1, kSupervisorExternalInterrupt),
      Csrs(kMideleg, kT1),
  });
  AppendEnterSupervisorModeUnderPaging(program, at);
  const Assembler::Constant handler = program.Load(kT1);
  program.Emit({
      Csrw(kStvec, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kSupervisorExternalInterrupt),
      Csrs(kSie, kT1),
  });
  program.Load(kT1, address);
  program.Load(kT2, at.result);
  program.Emit({
      kWfi,
      Li(kT3, 1U << kSupervisorInterruptsOn),
      // What the load would leave untouched, if it did not
      // happen.
      Li(kT0, 0),
      Csrs(kSstatus, kT3),
      Ld(kT0, kT1, 0),
      Sd(kT0, kT2, 0),
  });
  AppendSleepForEver(program);

  program.Set(handler, at.code + program.Here());
  program.Load(kT4, device);
  program.Emit({Sw(kZero, kT4, 0), kSret});
  return program.Assemble();
}

// Two programs that, in supervisor mode under paging and with floating
// point on, use the single at `address`. The first loads it into a
// floating-point register and stores what it got as its result. The
// second stores `value` there from a floating-point register and stores
// what is then there as its result. Both values are below 0x8000'0000, so
// that no sign is carried up. Then each sleeps.
inline Program LoadASingle(const Pages& at, std::uint64_t address) {
  Assembler program;
  program.Emit(SetFloatingPointState(kMstatus, kFloatingPointInitial));
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Load(kT1, address);
  program.Load(kT2, at.result);
  program.Emit({Flw(0, kT1, 0), FmvXW(kT0, 0), Sd(kT0, kT2, 0)});
  AppendSleepForEver(program);
  return program.Assemble();
}
inline Program StoreASingle(const Pages& at, std::uint64_t address,
                            Word value) {
  Assembler program;
  program.Emit(SetFloatingPointState(kMstatus, kFloatingPointInitial));
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Load(kT1, address);
  program.Load(kT2, at.result);
  program.Load(kT0, value);
  program.Emit(
      {FmvWX(1, kT0), Fsw(1, kT1, 0), Lw(kT0, kT1, 0), Sd(kT0, kT2, 0)});
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that executes `instructions` in machine mode, with the address
// `cell` in t1 and the address of its result, `result`, in t2. Then it
// sleeps.
inline Program RunWithACell(std::uint64_t cell, std::uint64_t result,
                            const Program& instructions) {
  Assembler program;
  program.Load(kT1, cell);
  program.Load(kT2, result);
  program.Emit(instructions);
  AppendSleepForEver(program);
  return program.Assemble();
}

// What a handler does to make a store of a word that a hart refused: it
// stores the low 32 bits of t0 a byte at a time at the address the trap
// says, which it has in t5. It uses t6.
inline Program StoreTheWordInT0AByteAtATimeAtT5() {
  return {
      Sb(kT0, kT5, 0), Srli(kT6, kT0, 8),  Sb(kT6, kT5, 1), Srli(kT6, kT0, 16),
      Sb(kT6, kT5, 2), Srli(kT6, kT0, 24), Sb(kT6, kT5, 3),
  };
}

// A program that, in supervisor mode with paging off and misaligned loads
// and stores handed down to that mode, puts `address` in t1 and `t0` in t0
// and executes `access`, an instruction that uses them. Its trap handler
// stores two words of the result, why the trap was taken, the cause with
// one added so that zero is no trap at all, and the address the trap says,
// which it leaves in t5 for `then_the_handler` to use. Then it returns to
// the instruction after, and the program stores one as a third word of its
// result, and sleeps.
inline Program TakeAMisalignedAccessInSupervisorMode(
    const Pages& at, std::uint64_t address, Word access,
    const Program& then_the_handler = {}, std::uint64_t t0 = 0) {
  Assembler program;
  program.Emit({
      Li(kT1, (1U << kMisalignedLoad) | (1U << kMisalignedStore)),
      Csrw(kMedeleg, kT1),
  });
  const Assembler::Constant handler = program.Load(kT1);
  program.Emit({
      Csrw(kStvec, kT1),
      // The mode to return to is supervisor, as InSupervisorMode
      // sets it.
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kPreviousMode),
      Csrs(kMstatus, kT1),
  });
  const Assembler::Constant supervisor = program.Load(kT1);
  program.Emit({Csrw(kMepc, kT1), kMret});

  program.Set(supervisor, at.code + program.Here());
  program.Load(kT1, address);
  program.Load(kT2, at.result);
  program.Load(kT0, t0);
  program.Emit({access, Li(kT3, 1), Sd(kT3, kT2, 16)});
  AppendSleepForEver(program);

  program.Set(handler, at.code + program.Here());
  program.Emit({
      Csrr(kT4, kScause),
      Addi(kT4, kT4, 1),
      Sd(kT4, kT2, 0),
      Csrr(kT5, kStval),
      Sd(kT5, kT2, 8),
  });
  program.Emit(then_the_handler);
  program.Emit({Csrr(kT4, kSepc), Addi(kT4, kT4, 4), Csrw(kSepc, kT4), kSret});
  return program.Assemble();
}

// A program in which machine mode reads a kernel's memory as the kernel
// would, the way a monitor does to look at the instruction a kernel
// trapped on. Supervisor mode, under paging, calls machine mode. Machine
// mode's handler, which is at `machine_modes_code` plus its place in the
// program since machine mode's own addresses are not translated, sets
// MPRV, loads the word at the virtual address `address`, stores it as the
// program's result, at the virtual address `at.result`, clears MPRV again
// and sleeps.
inline Program LoadAsSupervisorModeWouldFromMachineMode(
    const Pages& at, std::uint64_t machine_modes_code, std::uint64_t address) {
  Assembler program;
  const Assembler::Constant handler = program.Load(kT1);
  program.Emit(Csrw(kMtvec, kT1));
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Emit(kEcall);
  AppendSleepForEver(program);

  program.Set(handler, machine_modes_code + program.Here());
  // Both addresses first: once MPRV is set, a load from the program's own
  // pool would be translated too.
  program.Load(kT5, address);
  program.Load(kT6, at.result);
  program.Emit(SetInMstatus(kModifyPrivilege));
  program.Emit({Ld(kT0, kT5, 0), Sd(kT0, kT6, 0), Csrc(kMstatus, kT1)});
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that, in machine mode, where `satp` translates nothing,
// stores what `satp` reads as before anything has written it, and then
// writes each of `values` to it in turn and stores what it reads as after
// each. Its result is those words, at `result`. Then it sleeps.
inline Program StoreWhatSatpReadsAsBeforeAndAfterWriting(
    std::initializer_list<std::uint64_t> values, std::uint64_t result) {
  Assembler program;
  program.Load(kT2, result);
  program.Emit({Csrr(kT1, kSatp), Sd(kT1, kT2, 0)});
  std::int32_t next = 8;
  for (const std::uint64_t value : values) {
    program.Load(kT1, value);
    program.Emit({Csrw(kSatp, kT1), Csrr(kT1, kSatp), Sd(kT1, kT2, next)});
    next += 8;
  }
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that, in supervisor mode under paging, counts down from
// `iterations` (above zero) to one, storing the count as its result each
// time round: three instructions, one of them a store. Then it sleeps.
inline Program CountDownUnderPagingStoringEachCount(const Pages& at,
                                                    std::uint64_t iterations) {
  Assembler program;
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Load(kT2, at.result);
  program.Load(kT1, iterations);
  program.Emit({Sd(kT1, kT2, 0), Addi(kT1, kT1, -1), Bne(kT1, kZero, -8)});
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that turns paging on for itself, as an operating system does.
// Machine mode drops to supervisor mode where the program is, with paging
// off. There it writes `satp`, runs on at the same addresses, which its
// tables have to map onto themselves for that, and jumps to its virtual
// address. It stores the address of an instruction there as its result,
// and sleeps.
inline Program TurnPagingOnInSupervisorModeThenStoreWhereItRuns(
    const Pages& at) {
  Assembler program;
  program.Emit({
      Li(kT1, 3),
      Slli(kT1, kT1, kPreviousMode),
      Csrc(kMstatus, kT1),
      Li(kT1, 1),
      Slli(kT1, kT1, kPreviousMode),
      Csrs(kMstatus, kT1),
      // To the instruction after the return, four on from here.
      Auipc(kT1, 0),
      Addi(kT1, kT1, 16),
      Csrw(kMepc, kT1),
      kMret,
  });
  program.Load(kT1, SatpForSv39(at.root_table));
  program.Emit(Csrw(kSatp, kT1));
  const Assembler::Constant up_there = program.Load(kT1);
  program.Emit(Jalr(kZero, kT1, 0));
  program.Set(up_there, at.code + program.Here());
  program.Emit(Auipc(kT1, 0));
  program.Load(kT2, at.result);
  program.Emit(Sd(kT1, kT2, 0));
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that, in supervisor mode under paging, calls the code at the
// virtual address `code`, which a test has put there, and stores what that
// left in t0 as its result. Then it sleeps.
inline Program StoreWhatTheCodeAtAnAddressLeavesInT0(const Pages& at,
                                                     std::uint64_t code) {
  Assembler program;
  AppendEnterSupervisorModeUnderPaging(program, at);
  program.Emit(Li(kT0, 0));
  program.Load(kT1, code);
  program.Emit(Jalr(kRa, kT1, 0));
  program.Load(kT2, at.result);
  program.Emit(Sd(kT0, kT2, 0));
  AppendSleepForEver(program);
  return program.Assemble();
}

// A program that writes to the control and status register numbered `csr`
// and stores, as its result, why it trapped if it did: the trap's cause
// with one added, so that a result of zero is no trap at all. Then it
// sleeps.
inline Program StoreWhyWritingACsrTrapped(Word csr) {
  Program program;
  program.push_back(Auipc(kT3, 0));
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  program.push_back(Csrw(csr, kZero));
  AppendSleepForEver(program);

  const std::size_t handler_at = program.size();
  program.push_back(Csrr(kT1, kMcause));
  program.push_back(Addi(kT1, kT1, 1));
  program.push_back(Sw(kT1, kT3, kResultOffset));
  AppendSleepForEver(program);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

// A program that takes the supervisor external interrupt in supervisor
// mode, where it sleeps. Its handler, which a trap reaches only if it is
// taken in supervisor mode, quiets the device at `device` (an address as
// for StoreWordThenSleep) by writing to it, and returns to sleep.
inline Program HandleTheSupervisorExternalInterruptByWritingTo(
    std::uint64_t device) {
  Program sleep;
  AppendSleepForEver(sleep);
  return InSupervisorMode(
      kSupervisorExternalInterrupt, sleep,
      {Lui(kT0, static_cast<Word>(device >> 12U)), Sw(kZero, kT0, 0), kSret});
}

// The same, whose handler first stores what supervisor mode sees of the
// interrupt as the program's result: its enables (`sie`), and a word after
// them what is pending (`sip`).
inline Program StoreSieThenSipOnTheSupervisorExternalInterrupt(
    std::uint64_t device) {
  Program sleep;
  AppendSleepForEver(sleep);
  return InSupervisorMode(kSupervisorExternalInterrupt, sleep,
                          {
                              Csrr(kT1, kSie),
                              Sw(kT1, kT3, kResultOffset),
                              Csrr(kT1, kSip),
                              Sw(kT1, kT3, kResultOffset + 4),
                              Lui(kT0, static_cast<Word>(device >> 12U)),
                              Sw(kZero, kT0, 0),
                              kSret,
                          });
}

// A program that, with only the supervisor external interrupt handed down
// to it, tries in supervisor mode to enable all three of the supervisor's
// interrupts: software, timer and external, which are bits 1, 5 and 9. It
// stores what `sie` then reads as its result, and sleeps.
inline Program EnableEverySupervisorInterruptThenStoreSie() {
  Program body{
      Li(kT1, 0x222),
      Csrs(kSie, kT1),
      Csrr(kT1, kSie),
      Sw(kT1, kT3, kResultOffset),
  };
  AppendSleepForEver(body);
  return InSupervisorMode(kSupervisorExternalInterrupt, body, {kSret});
}

// A program that, in supervisor mode, asks for the supervisor software
// interrupt itself, by setting it pending in `sip`, and sleeps. Its handler
// takes the request back, adds one to the program's result, which is a
// count of the times it has run, and returns to sleep.
inline Program TakeASupervisorSoftwareInterruptOfItsOwnAsking() {
  Program ask_then_sleep{
      Li(kT1, 1U << kSupervisorSoftwareInterrupt),
      Csrs(kSip, kT1),
  };
  AppendSleepForEver(ask_then_sleep);
  return InSupervisorMode(kSupervisorSoftwareInterrupt, ask_then_sleep,
                          {
                              Li(kT1, 1U << kSupervisorSoftwareInterrupt),
                              Csrc(kSip, kT1),
                              Lw(kT4, kT3, kResultOffset),
                              Addi(kT4, kT4, 1),
                              Sw(kT4, kT3, kResultOffset),
                              kSret,
                          });
}

// A program that asks the machine timer for one interrupt and takes it.
// The timer's `mtimecmp` register is at `mtimecmp` and the interrupt is
// asked for when the timer has counted to `ticks` (below 2048). The handler
// puts the compare value out of reach again, counts down from
// `work_iterations` (below 2048), two instructions an iteration, if it is
// not 0, writes a word to `probe` and goes back to sleep. Both addresses are
// as for StoreWordThenSleep.
inline Program TakeOneTimerInterrupt(std::uint64_t mtimecmp, std::int32_t ticks,
                                     std::uint64_t probe,
                                     std::int32_t work_iterations = 0) {
  Program program;
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineTimerInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(Li(kT1, 1U << kInterruptsOn));
  program.push_back(Csrs(kMstatus, kT1));
  // The compare value is 64 bits, written as two words. Its high word is
  // all ones after reset, so the low word can go first.
  program.push_back(Lui(kT3, static_cast<Word>(mtimecmp >> 12U)));
  program.push_back(Li(kT1, ticks));
  program.push_back(Sw(kT1, kT3, 0));
  program.push_back(Sw(kZero, kT3, 4));
  AppendSleepForEver(program);

  const std::size_t handler_at = program.size();
  program.push_back(Li(kT1, -1));
  program.push_back(Sw(kT1, kT3, 4));
  if (work_iterations != 0) {
    program.push_back(Li(kT4, work_iterations));
    program.push_back(Addi(kT4, kT4, -1));
    program.push_back(Bne(kT4, kZero, -4));
  }
  program.push_back(Lui(kT0, static_cast<Word>(probe >> 12U)));
  program.push_back(Sw(kZero, kT0, 0));
  program.push_back(kMret);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

// A program that executes `wfi` `times` times over (below 2048) with the
// machine timer's interrupt pending all the while, writes a word to
// `probe`, and then disables the interrupt and sleeps. The interrupt is
// enabled in `mie`, so it ends every `wfi` at once, and interrupts as a
// whole are switched off, so it is never taken. Both addresses are as for
// StoreWordThenSleep, and each time round the loop is three instructions.
inline Program ExecuteWfiWithTheTimerInterruptPendingThenStoreWord(
    std::uint64_t mtimecmp, std::uint64_t probe, std::int32_t times) {
  Program program;
  program.push_back(Lui(kT3, static_cast<Word>(mtimecmp >> 12U)));
  program.push_back(Sw(kZero, kT3, 0));
  program.push_back(Sw(kZero, kT3, 4));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineTimerInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(Li(kT4, times));
  program.push_back(kWfi);
  program.push_back(Addi(kT4, kT4, -1));
  program.push_back(Bne(kT4, kZero, -8));
  program.push_back(Lui(kT0, static_cast<Word>(probe >> 12U)));
  program.push_back(Sw(kZero, kT0, 0));
  program.push_back(Csrw(kMie, kZero));
  AppendSleepForEver(program);
  return program;
}

// A program that takes interrupts from one device through a PLIC, the way
// an operating system does. It gives the PLIC's source 1 a priority,
// enables it, switches the external interrupt on and sleeps. Its handler
// claims the interrupt from the PLIC, quiets the device at `device` by
// writing to it, tells the PLIC it has completed, and returns to sleep.
// `plic` and `device` are addresses as for StoreWordThenSleep.
inline Program HandleInterruptsThroughAPlic(std::uint64_t plic,
                                            std::uint64_t device) {
  Program program;
  const std::size_t auipc_at = program.size();
  program.push_back(Auipc(kT2, 0));
  const std::size_t addi_at = program.size();
  program.push_back(0);  // filled in below, once the handler's place is known
  program.push_back(Csrw(kMtvec, kT2));
  // Source 1: priority 1, at the PLIC's offset 4.
  program.push_back(Lui(kT3, static_cast<Word>(plic >> 12U)));
  program.push_back(Li(kT1, 1));
  program.push_back(Sw(kT1, kT3, 4));
  // Source 1's enable bit, at offset 0x2000.
  program.push_back(Lui(kT3, static_cast<Word>((plic + 0x2000) >> 12U)));
  program.push_back(Li(kT1, 1U << 1U));
  program.push_back(Sw(kT1, kT3, 0));
  // t4 = offset 0x20'0000, where the threshold is, and the claim register
  // 4 further on. The threshold stays at 0.
  program.push_back(Lui(kT4, static_cast<Word>((plic + 0x20'0000) >> 12U)));
  program.push_back(Li(kT1, 1));
  program.push_back(Slli(kT1, kT1, kMachineExternalInterrupt));
  program.push_back(Csrs(kMie, kT1));
  program.push_back(Li(kT1, 1U << kInterruptsOn));
  program.push_back(Csrs(kMstatus, kT1));
  AppendSleepForEver(program);

  const std::size_t handler_at = program.size();
  program.push_back(Lw(kT1, kT4, 4));  // claim
  program.push_back(Lui(kT0, static_cast<Word>(device >> 12U)));
  program.push_back(Sw(kZero, kT0, 0));  // quiet the device
  program.push_back(Sw(kT1, kT4, 4));    // complete
  program.push_back(kMret);

  program[addi_at] =
      Addi(kT2, kT2, static_cast<std::int32_t>((handler_at - auipc_at) * 4));
  return program;
}

}  // namespace riscv

#endif  // TESTS_CPP_SUPPORT_RISCV_PROGRAM_H_
