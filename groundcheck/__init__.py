"""GroundCheck: say which claims in an AI answer a reference document supports."""
from .text import Config
from .verify import check, CONTRADICTED, PARTIAL, SUPPORTED, UNSUPPORTED

__all__ = ["check", "Config", "SUPPORTED", "PARTIAL", "UNSUPPORTED", "CONTRADICTED"]
__version__ = "3.0.0"
