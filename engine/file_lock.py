# -*- coding: utf-8 -*-
"""跨进程文件锁（0-Token）：保护「读-改-写」「扫描-分配-追加」这类必须互斥的窗口。

- Windows 用 msvcrt.locking、POSIX 用 fcntl.flock，锁随进程句柄释放（持锁进程被强杀也不会留下死锁）；
- 等待超过 timeout 仍拿不到锁、或锁文件本身不可用时降级为「无锁继续」并告警，绝不阻断写作流程——
  调用方的写入仍各自是原子的，最坏退化为后写覆盖语义。
"""
import os
import sys
import time


class FileLock:
    """用法：with FileLock(path, timeout=10.0, label="章状态文件"): ..."""

    def __init__(self, path, timeout: float = 10.0, label: str = ""):
        self.path = path
        self.timeout = max(0.0, float(timeout))
        self.label = label
        self._fh = None
        self._locked = False

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a+b")
            self._fh.seek(0)
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        sys.stderr.write("[file_lock][WARNING] %s：写锁等待超时，降级为无锁继续（并发写可能相互覆盖）\n" % self.label)
                        break
                    time.sleep(0.02)
        except Exception:
            self._fh = None  # 锁文件不可用：降级为无锁
        return self

    def __exit__(self, *exc):
        try:
            if self._fh is not None:
                try:
                    if self._locked:
                        self._fh.seek(0)
                        if os.name == "nt":
                            import msvcrt
                            msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                self._fh.close()
        except Exception:
            pass
        return False
