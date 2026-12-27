"""The error for "there is no CAD kernel here": one type, with its text built in one place."""

from __future__ import annotations


class NoCadKernelError(ImportError):
    """Geometry was asked for, and no CAD kernel can be loaded.

    A fault of the installation, not of the object being drawn or written: code that skips an object
    it cannot build must let this one through."""

    @classmethod
    def from_adacpp(cls, error: ImportError) -> "NoCadKernelError":
        """The error to raise for ``error``, what importing adacpp raised. Its reason is told only when
        adacpp is installed: for a missing package the text already says all there is to say."""
        text = "Geometry needs the adacpp CAD kernel: install the conda-forge package `ada-cpp`."
        missing = isinstance(error, ModuleNotFoundError) and error.name == "adacpp"
        if not missing:
            text += f" adacpp is installed here, but failed to load: {error}"
        return cls(text)
