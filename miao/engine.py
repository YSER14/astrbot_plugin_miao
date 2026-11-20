"""Own the isolated Node process and bounded bidirectional JSON-line requests.

Example:
    async with Engine(runtime_root) as engine:
        status = await engine.request("health", {})

The worker has no QQ login. Platform and account calls return to an explicit
Python callback; a child process cannot request arbitrary Python execution.

Worker stderr carries request URLs and cookies (upstream logs them on failure),
so every line passes redact_secrets() before it reaches this module's logger.
RedactingFilter applies the same rules to every record printed by AstrBot's and
the plugin's own handlers (file, console, WebUI, trace). The root logger is
deliberately left alone: it is shared with the framework and other libraries.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

Callback = Callable[[str, dict], Awaitable[object]]
LOG = logging.getLogger(__name__)
MAX_LINE = 8 * 1024 * 1024

# --- 日志脱敏 ---
# worker/redact.mjs 已经在 stderr 前抹过一遍，这里是第二道防线：worker 换版、漏打
# 或者老版本部署时，明文凭据仍然不能进 Python 日志。两边的 key 集合和行长度上限
# 必须一起改，否则同样的行在两边会得到不同结果。
REDACTED = "<REDACTED>"
MAX_LOG_LINE = 200
SECRET_KEYS = frozenset(
    {
        "authkey",
        "login_ticket",
        "stoken",
        "stoken_v2",
        "cookie_token",
        "cookie_token_v2",
        "ltoken",
        "ltoken_v2",
        "ltuid",
        "cookies",
        "cookie",
        "account_id",
        "set-cookie",  # 只在 "key: value" 头形态里出现
    }
)
# 长 key 排前面，cookie_token 先于 cookie、stoken_v2 先于 stoken 命中。
_KEY_TEXT = "|".join(sorted(SECRET_KEYS, key=len, reverse=True))
_URL_PATTERN = re.compile(r"\bhttps?://[^\s\"'<>`]+", re.IGNORECASE)
# "authkey":"abc" / 'authkey': 123 两种引号都认，未加引号的值也一起换掉。
_JSON_PAIR = re.compile(
    rf"""(["'])({_KEY_TEXT})\1(\s*:\s*)("[^"]*"|'[^']*'|[^,}}\s]+)""",
    re.IGNORECASE,
)
# Cookie: xxx / authkey: xxx 这种头形态，冒号后面到行尾都算值。
_HEADER = re.compile(rf"""(?<![\w"'])({_KEY_TEXT})\s*:\s*[^\n]*""", re.IGNORECASE)
# key=value 形态，值到 & 空白 引号 逗号 分号 为止，后面的其它参数保留。
_PLAIN_PAIR = re.compile(rf"""(?<!\w)({_KEY_TEXT})\s*=\s*([^&\s"',;]+)""", re.IGNORECASE)
_QUERY_SPLIT = re.compile(r"[&;]")


def _redact_url(match: re.Match[str]) -> str:
    """带敏感参数的 URL 只留 host + path；普通 query（分页、语言）原样保留。"""
    url = match.group(0)
    head, mark, query = url.partition("?")
    if not mark:
        return url
    for pair in _QUERY_SPLIT.split(query):
        key = pair.partition("=")[0].strip().lower()
        if key in SECRET_KEYS:
            return f"{head}?{REDACTED}"
    return url


def _redact_json_pair(match: re.Match[str]) -> str:
    """保留 JSON 的引号形态，只把值换成占位符。"""
    quote, key, separator, value = match.groups()
    if value[:1] and value[:1] in "\"'":
        kept = f"{value[0]}{REDACTED}{value[0]}"
    else:
        kept = f'"{REDACTED}"'
    return f"{quote}{key}{quote}{separator}{kept}"


def _redact_line(line: str) -> str:
    """Replace credential values in one line; the caller decides whether to cap it.

    Args:
        line: One line of text, already split into lines by the caller.

    Returns:
        The same line with secret values replaced by ``<REDACTED>``, and a URL
        that carries a secret query shrunk to host and path.
    """
    line = _URL_PATTERN.sub(_redact_url, line)  # 先整条 URL，避免后面把 URL 拆散
    line = _JSON_PAIR.sub(_redact_json_pair, line)  # "authkey":"abc" 这种 JSON 形态
    line = _HEADER.sub(  # Cookie: xxx 这种头形态，冒号后面到行尾都算值
        lambda match: f"{match.group(1)}: {REDACTED}", line
    )
    line = _PLAIN_PAIR.sub(  # authkey=xxx 这种 query 形态，只换值，其它参数保留
        lambda match: f"{match.group(1)}={REDACTED}", line
    )
    return line


def redact_secrets(text: str) -> str:
    """Replace credential values in worker diagnostics, then cap every line.

    Args:
        text: Raw stderr text from the worker; may contain several lines.

    Returns:
        The same text with secret values replaced by ``<REDACTED>``, a URL that
        carries a secret query shrunk to host and path, and every line capped at
        ``MAX_LOG_LINE`` characters.
    """
    lines = []
    for line in str(text).split("\n"):  # 与 worker/redact.mjs 一样按 \n 切行，逐行判断
        line = _redact_line(line)  # 这一行的凭据值先全部换成占位符
        lines.append(line[:MAX_LOG_LINE] + "…" if len(line) > MAX_LOG_LINE else line)
    return "\n".join(lines)


def redact_log_text(text: str) -> str:
    """Replace credential values in one finished log message, without capping it.

    日志行和 worker stderr 不是一回事：日志已经格式化好，截断会把前因后果切掉，
    排障时看不出这条记录原本想说什么。所以这里只打码，不设长度上限。

    Args:
        text: The complete message text, typically ``LogRecord.getMessage()``.

    Returns:
        The same text with credential values replaced by ``<REDACTED>``.
    """
    return "\n".join(_redact_line(line) for line in str(text).split("\n"))


class RedactingFilter(logging.Filter):
    """Mask credential values in every record this filter's handler writes.

    只打码消息文本，事件本身照旧：级别、logger 名、时间、来源、异常栈都不动，
    也从不返回 False，所以一条日志都不会被吞掉。

    A handler filter sees records emitted by the logger itself *and* by child
    loggers that bubble up, which is why :func:`install_log_redaction` attaches it
    to handlers instead of loggers.

    Example:
        handler.addFilter(RedactingFilter())
    """

    # 插件重载后 RedactingFilter 会变成另一个类对象，isinstance 认不出旧实例；
    # 用这个类属性当标记，去重和卸载都能跨模块实例工作。
    miao_log_redaction = True

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()  # 先把 %s 参数展开成一条完整文本
            record.msg = redact_log_text(text)  # 打码后的文本写回 record
            record.args = ()  # 参数已展开，清空避免 handler 再格式化一次
        except Exception:
            return True  # 打码自己出错就按原样放行：宁可漏打码，也不能吞掉日志
        return True


# 日志出口。插件子模块用 logging.getLogger(__name__)，那些记录最终冒泡到 root。
# root 故意不挂：它是框架和第三方库共用的出口，插件退出后不该在那里留下自己的
# Filter；代价是冒泡到 root 的那些记录（插件子模块的日志）不再打码。
_PLUGIN_LOGGER_PREFIX = "astrbot.plugin."  # 框架给每个插件建的专属 logger 前缀
_SHARED_LOGGER_NAMES = (
    "astrbot",  # 全局 logger：控制台和文件 sink 都挂在它的 handler 上
    "astrbot.trace",  # trace 文件
)
# 装过的 (出口, Filter) 对：卸载时按记录摘自己挂的那一个，不去扫现挂清单。
_INSTALLED: list[tuple[logging.Handler, logging.Filter]] = []


def _log_sinks(package: str) -> list[logging.Logger]:
    """List the loggers whose handlers print this plugin's records.

    Args:
        package: The plugin package name (``__package__``); its last dotted part
            is the plugin name used by ``astrbot.plugin.<name>``.

    Returns:
        The global, trace, and plugin loggers, each once.
    """
    plugin = package.rpartition(".")[2] or package
    names = [*_SHARED_LOGGER_NAMES, f"{_PLUGIN_LOGGER_PREFIX}{plugin}"]
    return [logging.getLogger(name) for name in names]


def install_log_redaction(package: str) -> None:
    """Attach one RedactingFilter to every handler that can print our records.

    Filters go on handlers, not loggers: a logger filter only sees records that
    logger emits, while every record bubbling up passes through the ancestor's
    handlers. Attaching here therefore covers the loguru file sink and the
    console (both reached through ``_LoguruInterceptHandler``), the WebUI queue
    handler, and the trace file.

    Safe to call again after a plugin reload: a handler that already carries a
    marked filter is left alone, so reloading never stacks a second filter. Only
    filters added by this call are recorded for :func:`remove_log_redaction`;
    a filter another module instance installed stays that instance's to remove.
    Only in-memory logging state changes; nothing is written to disk.

    Args:
        package: The plugin package name (``__package__``).
    """
    for logger in _log_sinks(package):
        for handler in logger.handlers:
            if any(
                getattr(item, "miao_log_redaction", False) for item in handler.filters
            ):
                continue  # 这条出口已经挂过（插件重载后就是这样），不再挂第二个
            mask = RedactingFilter()
            handler.addFilter(mask)
            _INSTALLED.append((handler, mask))  # 记下自己挂的这一对，卸载时只按记录摘


def remove_log_redaction() -> None:
    """Remove the filters this plugin installed; the framework keeps its handlers.

    Only the recorded pairs are touched: a marked filter that another module
    instance (or a previous plugin load) put on a handler is not ours to remove.
    """
    still: list[tuple[logging.Handler, logging.Filter]] = []  # 这次没摘到的记录
    for handler, item in _INSTALLED:
        if item in handler.filters:  # 这个 Filter 还挂在这条出口上
            handler.removeFilter(item)  # 只按记录摘自己挂的那一个
            continue  # 摘到了，这条记录用完就丢
        still.append((handler, item))  # 已经不在了，记录留着
    _INSTALLED[:] = still  # 只丢掉摘掉的记录，未摘到的保留


# The bridge routes console output to stderr. Upstream reports failures with
# console.log(err), so these markers decide what is worth keeping on disk.
ERROR_MARKS = (
    "Error:",
    "Error [",
    "TypeError",
    "ReferenceError",
    "RangeError",
    "SyntaxError",
    "UnhandledPromiseRejection",
    "ECONNRESET",
    "ECONNREFUSED",
    "ETIMEDOUT",
    "ENOTFOUND",
    "失败",
    # 浏览器强制清理：只有 renderer 关闭超时或失败时才会打印，运维必须看到这一行。
    "render browser close",
    # 页面清理失败/超时：渲染队列靠它放行，异常不能被当成普通诊断丢掉。
    "render page close",
)
STACK_LINES = 6


class EngineError(RuntimeError):
    """Report a worker failure without exposing remote stack or credentials."""


class Engine:
    """Keep worker requests isolated and release all resources on shutdown."""

    def __init__(
        self,
        root: Path,
        *,
        node: str = "node",
        timeout: float = 45,
        callback: Callback | None = None,
    ):
        self.root = Path(root).resolve()
        self.node = node
        self.timeout = timeout
        self.callback = callback
        self.process: asyncio.subprocess.Process | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.callbacks: set[asyncio.Task] = set()
        self.readers: list[asyncio.Task] = []
        self.write_lock = asyncio.Lock()
        self.start_lock = asyncio.Lock()
        self.sequence = 0
        self.closing = False

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def start(self):
        """Start one prepared runtime, never a Yunzai or QQ process.

        Raises:
            EngineError: If the runtime is missing or the engine is closed.
        """
        async with self.start_lock:
            if self.closing:
                raise EngineError("Engine is closed")
            if self.process is not None and self.process.returncode is None:
                return
            if self.readers:
                await asyncio.gather(*self.readers, return_exceptions=True)
                self.readers.clear()
            entry = self.root / "bridge" / "main.mjs"
            if not entry.is_file():
                raise EngineError("Runtime is not prepared")
            self.process = await asyncio.create_subprocess_exec(
                self.node,
                str(entry),
                cwd=self.root,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_LINE,
            )
            process = self.process
            self.readers = [
                asyncio.create_task(self._read(process)),
                asyncio.create_task(self._logs(process)),
            ]

    async def _write(self, packet: dict):
        raw = (json.dumps(packet, ensure_ascii=False) + "\n").encode()
        if len(raw) > MAX_LINE:
            raise EngineError("Worker packet exceeds limit")
        async with self.write_lock:
            if not self.process or self.process.returncode is not None:
                raise EngineError("Worker is not running")
            self.process.stdin.write(raw)
            await self.process.stdin.drain()

    async def request(self, method: str, params: dict, *, timeout: float | None = None):
        """Run an isolated request and cancel it if the caller or deadline ends.

        Args:
            method: An action explicitly implemented by the worker.
            params: JSON-serializable action arguments.
            timeout: Optional trusted deadline for long-running media recognition.

        Returns:
            The worker's JSON result.

        Raises:
            EngineError: If the worker exits or rejects the request.
            TimeoutError: If the action exceeds its deadline.
        """
        await self.start()
        if len(self.pending) >= 16:
            raise EngineError("Worker request capacity exceeded")
        self.sequence += 1
        ident = str(self.sequence)
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        try:
            await self._write(
                {"kind": "request", "id": ident, "method": method, "params": params}
            )
            return await asyncio.wait_for(
                future, timeout if timeout is not None else self.timeout
            )
        except (asyncio.CancelledError, TimeoutError):
            try:
                await self._write({"kind": "cancel", "id": ident})
            except (EngineError, BrokenPipeError, ConnectionResetError):
                pass
            raise
        finally:
            self.pending.pop(ident, None)

    async def _read(self, process: asyncio.subprocess.Process):
        """Drain responses while callback jobs run independently to avoid deadlock."""
        try:
            while raw := await process.stdout.readline():
                try:
                    packet = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    raise EngineError(
                        "Worker emitted an invalid protocol packet"
                    ) from None
                if packet.get("kind") == "callback":
                    if len(self.callbacks) >= 32:
                        await self._write(
                            {
                                "kind": "callback_result",
                                "id": packet.get("id"),
                                "error": "Callback capacity exceeded",
                            }
                        )
                        continue
                    task = asyncio.create_task(self._callback(packet))
                    self.callbacks.add(task)
                    task.add_done_callback(self.callbacks.discard)
                    continue
                future = self.pending.get(str(packet.get("id")))
                if future is None or future.done():
                    continue
                if packet.get("error"):
                    future.set_exception(EngineError(str(packet["error"])[:300]))
                else:
                    future.set_result(packet.get("result"))
        except (OSError, ValueError, EngineError) as exc:
            LOG.warning("Miao worker protocol stopped: %s", type(exc).__name__)
        finally:
            for future in tuple(self.pending.values()):
                if not future.done():
                    future.set_exception(EngineError("Worker disconnected"))

    async def _callback(self, packet: dict):
        try:
            if self.callback is None:
                raise EngineError("Callback is unavailable")
            result = await asyncio.wait_for(
                self.callback(
                    str(packet.get("method", "")), packet.get("params") or {}
                ),
                self.timeout,
            )
            response = {"kind": "callback_result", "id": packet["id"], "result": result}
        except Exception:
            # Remote callers get a stable error, not a traceback containing data.
            response = {
                "kind": "callback_result",
                "id": packet["id"],
                "error": "Platform callback failed",
            }
        try:
            await self._write(response)
        except (EngineError, BrokenPipeError, ConnectionResetError):
            pass

    async def _logs(self, process: asyncio.subprocess.Process):
        """Keep worker failure output readable without persisting all chatter.

        The bridge already keeps its own logging off the stdout protocol stream,
        so stderr is the only place an upstream exception or stack can appear.
        Ordinary diagnostics stay at debug level; a marked line promotes itself
        and the following stack frames to warning so a failed command leaves a
        cause behind.

        Every line is redacted first: the promoted line and its stack frames are
        the exact places upstream prints request URLs and cookies, so nothing is
        classified or logged before redact_secrets() has run.
        """
        follow = 0
        while raw := await process.stderr.readline():
            line = redact_secrets(raw.decode("utf-8", "replace").strip())
            if not line:
                continue
            if any(mark in line for mark in ERROR_MARKS):
                follow = STACK_LINES
                LOG.warning("Miao worker error: %s", line)
            elif follow:
                follow -= 1
                LOG.warning("Miao worker detail: %s", line)
            else:
                LOG.debug("Miao worker diagnostic received")

    async def close(self):
        """Cancel callbacks and stop the child without leaving unread pipes."""
        self.closing = True
        for task in tuple(self.callbacks):
            task.cancel()
        await asyncio.gather(*self.callbacks, return_exceptions=True)
        process = self.process
        if process is not None and process.returncode is None:
            try:
                await self._write(
                    {
                        "kind": "request",
                        "id": "shutdown",
                        "method": "shutdown",
                        "params": {},
                    }
                )
                await asyncio.wait_for(process.wait(), 5)
            except (TimeoutError, EngineError, BrokenPipeError, ConnectionResetError):
                process.kill()
                await process.wait()
        for task in self.readers:
            task.cancel()
        await asyncio.gather(*self.readers, return_exceptions=True)
        self.readers.clear()
        self.process = None
