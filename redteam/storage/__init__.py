"""存储组公开入口：外部只从这里 import。"""
from .sqlite import Storage

__all__ = ["Storage"]
