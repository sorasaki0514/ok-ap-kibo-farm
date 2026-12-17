from __future__ import annotations

import random
import winsound


class WatchdogTimeoutError(RuntimeError):
    """连续异常或长时间无实质进展时主动熔断停机，防止脚本死循环霸占前台与鼠标。"""


class TaskWatchdog:
    """运行看门狗：监测无实质进展超时与连续失败次数，超限立即抛出熔断异常。"""

    def __init__(self, task, stall_timeout: float = 45.0, max_consecutive_failures: int = 3):
        self.task = task
        self.stall_timeout = max(10.0, float(stall_timeout))
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self.last_progress_at = task.active_time()
        self.consecutive_failures = 0

    def beat(self) -> None:
        """记录一次实质进展（如扫到新奇波、装上奇波、完成一轮技能），重置看门狗。"""
        self.last_progress_at = self.task.active_time()
        self.consecutive_failures = 0

    def check(self, stage_desc: str = "") -> None:
        elapsed = self.task.active_time() - self.last_progress_at
        if elapsed >= self.stall_timeout:
            detail = f"（阶段：{stage_desc}）" if stage_desc else ""
            raise WatchdogTimeoutError(
                f"连续 {elapsed:.1f} 秒无实质进展{detail}，已触发安全熔断自动停机，释放鼠标控制权。"
            )

    def record_failure(self, reason: str) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.max_consecutive_failures:
            raise WatchdogTimeoutError(
                f"连续失败 {self.consecutive_failures} 次（最近原因：{reason}），已触发安全熔断自动停机。"
            )


def rand_down_time(base: float = 0.06, spread: float = 0.02) -> float:
    """生成带微小自然波动的按键/鼠标按压时长。"""
    return max(0.03, base + random.uniform(-spread, spread))


def human_sleep(task, base: float, ratio: float = 0.16, min_sec: float = 0.03) -> None:
    """带自然随机抖动的等待，避免机械等间隔重复。"""
    if base <= 0:
        return
    spread = min(0.18, base * ratio)
    task.sleep(max(min_sec, base + random.uniform(-spread, spread)))


def _is_input_focus_error(exc: BaseException) -> bool:
    """判断是否为新版 ok-ap 抛出的 InputFocusError（失焦/鼠标被遮挡或移位）。"""
    return exc.__class__.__name__ == "InputFocusError"


def _try_refocus_game(task) -> None:
    """在捕获 InputFocusError 后主动把游戏窗口重新置前，便于下一轮重试。"""
    try:
        hwnd_getter = getattr(task, "get_game_hwnd", None)
        hwnd = hwnd_getter() if callable(hwnd_getter) else None
        if not hwnd:
            return
        from src.interaction.mouse import ensure_foreground

        ensure_foreground(hwnd, activate=True)
    except Exception:
        pass


def _retry_on_focus_error(task, action_label: str, fn, *, max_retries: int = 5):
    """包装可能触发 InputFocusError 的鼠标/滚轮输入，偶发失焦时自动置前并退避重试。"""
    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            return fn()
        except Exception as exc:
            if not _is_input_focus_error(exc) or attempt >= max_retries:
                raise
            log_fn = getattr(task, "log_info", None)
            if callable(log_fn):
                log_fn(
                    f"[焦点重试 {attempt}/{max_retries - 1}] {action_label}被拦截（{exc}），重新置前游戏窗口后重试..."
                )
            task.sleep(min(1.5, 0.45 * attempt))
            _try_refocus_game(task)


def human_scroll(
    task,
    x: float,
    y: float,
    count: int,
    *,
    jitter_rel: float = 0.004,
    after_sleep: float = 0.0,
    max_retries: int = 5,
) -> None:
    """带 InputFocusError 自动置前重试与微小坐标抖动的滚轮封装。"""
    rx = min(0.99, max(0.01, float(x) + random.uniform(-jitter_rel, jitter_rel)))
    ry = min(0.99, max(0.01, float(y) + random.uniform(-jitter_rel, jitter_rel)))
    _retry_on_focus_error(
        task,
        f"滚轮({rx:.2f},{ry:.2f},{count})",
        lambda: task.scroll_relative(rx, ry, count, after_sleep=0),
        max_retries=max_retries,
    )
    if after_sleep > 0:
        human_sleep(task, after_sleep)


def human_click(
    task,
    target,
    y: float | None = None,
    *,
    jitter_rel: float = 0.004,
    down_time: float | None = None,
    after_sleep: float = 0.0,
    max_retries: int = 4,
) -> bool:
    """拟人化点击：在按钮 Box 内或相对坐标安全半径内加入随机微小偏移与随机按压时长，并自动重试偶发 InputFocusError。"""
    dt = rand_down_time(0.06 if down_time is None else down_time, 0.018)
    sleep_after = max(0.0, after_sleep + random.uniform(-min(0.05, after_sleep * 0.15), min(0.08, after_sleep * 0.2))) if after_sleep > 0 else 0.0

    # 相对坐标 (x, y)
    if y is not None and isinstance(target, (int, float)):
        rx = min(0.99, max(0.01, float(target) + random.uniform(-jitter_rel, jitter_rel)))
        ry = min(0.99, max(0.01, float(y) + random.uniform(-jitter_rel, jitter_rel)))
        return _retry_on_focus_error(
            task,
            f"点击({rx:.2f},{ry:.2f})",
            lambda: task.click(rx, ry, down_time=dt, after_sleep=sleep_after),
            max_retries=max_retries,
        )

    # Box 对象：在 Box 中心 ±22% 安全范围内随机落点（上限 ±10px）
    if hasattr(target, "x") and hasattr(target, "y") and hasattr(target, "width") and hasattr(target, "height"):
        w = getattr(task, "width", 1920) or 1920
        h = getattr(task, "height", 1080) or 1080
        dx = min(10.0, target.width * 0.22)
        dy = min(8.0, target.height * 0.22)
        cx = (target.x + target.width * 0.5 + random.uniform(-dx, dx)) / w
        cy = (target.y + target.height * 0.5 + random.uniform(-dy, dy)) / h
        cx = min(0.99, max(0.01, cx))
        cy = min(0.99, max(0.01, cy))
        return _retry_on_focus_error(
            task,
            f"点击({cx:.2f},{cy:.2f})",
            lambda: task.click(cx, cy, down_time=dt, after_sleep=sleep_after),
            max_retries=max_retries,
        )

    return _retry_on_focus_error(
        task,
        "点击目标",
        lambda: task.click(target, down_time=dt, after_sleep=sleep_after),
        max_retries=max_retries,
    )


def beep_notify(enabled: bool = True, *, alert: bool = False) -> None:
    if not enabled:
        return
    try:
        if alert:
            winsound.Beep(520, 220)
            winsound.Beep(420, 280)
        else:
            winsound.Beep(880, 160)
            winsound.Beep(1175, 240)
    except Exception:
        pass
