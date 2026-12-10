"""扫描结果阅览的纯逻辑：状态归类、统计、筛选、排序（不依赖 GUI，可离线单测）。"""

from __future__ import annotations

from pathlib import Path

from .store import element_key, kibo_no_sort_key

STATUS_FILTERS = (
    ("全部状态", ""),
    ("待刷", "pending"),
    ("已完成", "done"),
    ("未解锁剪影", "locked"),
    ("盒子里没有", "missing"),
)


def status_of(entry) -> tuple[str, str]:
    """返回 (显示文案, 筛选键)。"""
    if not entry.unlocked:
        return "未解锁（剪影）", "locked"
    if entry.skill_done:
        return "生态任务已完成", "done"
    if entry.missing_in_box:
        return "盒子里没有", "missing"
    return "待刷", "pending"


def count_stats(entries) -> dict:
    unlocked = sum(1 for entry in entries if entry.unlocked)
    pending = sum(1 for entry in entries if entry.unlocked and not entry.skill_done and not entry.missing_in_box)
    done = sum(1 for entry in entries if entry.skill_done)
    star = sum(entry.star_reward_remaining for entry in entries if entry.star_reward_remaining > 0)
    return {
        "unlocked": unlocked,
        "locked": len(entries) - unlocked,
        "pending": pending,
        "done": done,
        "star": star,
    }


def sort_key(entry) -> tuple:
    """默认按编号顺序（NO.1、NO.2 … NO.11A … NO.156），与属性无关，便于对照游戏内图鉴。"""
    return kibo_no_sort_key(entry.no)


def file_stamp(path) -> float:
    """台账文件 mtime（秒）；不存在或不可读时返回 0.0，用于判断界面是否需要重载。"""
    try:
        target = Path(path)
        return target.stat().st_mtime if target.is_file() else 0.0
    except OSError:
        return 0.0


def compare_no(left: str, right: str) -> bool:
    """编号比较：按 (数字, 字母) 排序，避免 "NO.10" 被排到 "NO.9" 前面。"""
    return kibo_no_sort_key(left) < kibo_no_sort_key(right)


def filter_entries(entries, *, element: str = "", status: str = "", keyword: str = "") -> list:
    """按属性 / 状态 / 关键字过滤，返回 [(entry, 状态文案)]。"""
    keyword = (keyword or "").strip().lower()
    rows = []
    for entry in entries:
        label, status_key = status_of(entry)
        if element and element_key(entry.element) != element:
            continue
        if status and status_key != status:
            continue
        if keyword and keyword not in str(entry.no).lower() and keyword not in (entry.name or "").lower():
            continue
        rows.append((entry, label))
    return rows
