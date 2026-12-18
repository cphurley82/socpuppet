"""🎭 A stand-in for openai-harmony, which has no riscv64 wheel.

vLLM 0.32 imports it at `from vllm import LLM`, for gpt-oss's chat format,
whatever the model, and names its types in tables and request models at
import. This answers every name, and every attribute of every name, with a
class that fails only when it is called, so vLLM imports and serves any model
that is not gpt-oss.
"""


class _AnyAttribute(type):
    def __getattr__(cls, name: str) -> type:
        if name.startswith("__"):
            raise AttributeError(name)
        return _AnyAttribute(name, (_Missing,), {})


class _Missing(metaclass=_AnyAttribute):
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("openai-harmony is a stand-in on riscv64")

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: object, handler: object
    ) -> object:
        # vLLM's request models name harmony's types as fields.
        from pydantic_core import core_schema

        return core_schema.any_schema()


def __getattr__(name: str) -> type:
    if name.startswith("__"):
        raise AttributeError(name)
    return _AnyAttribute(name, (_Missing,), {})
