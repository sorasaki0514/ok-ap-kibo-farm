"""扫描结果浏览页：在 ok-ap 的「游戏」区加一个「奇波图鉴」页，只读台账、不碰游戏。

数据来源与任务完全一致（kibo_lib.store 的 user_data/kibo_farm_state.json），
名字/属性缺失时用内置图鉴补全，支持按属性、状态、关键字筛选。
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ok.ui.qt.widget.CustomTab import CustomTab

from kibo_lib.catalog import KiboCatalog
from kibo_lib.report_view import STATUS_FILTERS, compare_no, count_stats, file_stamp, filter_entries, sort_key
from kibo_lib.store import ALL_ELEMENTS, KiboFarmStore

try:
    # 与宿主完全一致：ok-ap 界面里的「刷新 / 分享 / 打开方案目录」都是这个类，跟随主题
    from ok.ui.qt.kit.buttons import Button as _PushButton
except Exception:
    try:
        from qfluentwidgets import PushButton as _PushButton
    except Exception:  # 都没有时退回 Qt 原生按钮（下方会补一份可见样式）
        _PushButton = QPushButton

_HEADERS = ("编号", "名字", "属性", "捕捉地图", "生态任务", "星结奖励", "状态", "更新时间")


class _SortItem(QTableWidgetItem):
    """编号列专用：按 (数字, 字母) 排序，点表头排序也不会出现 NO.10 排在 NO.9 前面。"""

    def __lt__(self, other):
        if isinstance(other, _SortItem):
            return compare_no(self.text(), other.text())
        return super().__lt__(other)


class KiboReportTab(CustomTab):
    """奇波扫描结果阅览页。"""

    @property
    def name(self):
        return "奇波图鉴"

    def __init__(self):
        super().__init__()
        self.catalog = KiboCatalog.load()
        self.store: KiboFarmStore | None = None
        self.entries: list = []
        self._loaded_stamp: float | None = None
        self._build_ui()
        # 台账被扫描任务改写后自动更新：切回本页立即比对，停留本页时每 3 秒比对一次
        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self._reload_if_changed)
        self.reload()

    def showEvent(self, event):
        super().showEvent(event)
        self._reload_if_changed()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _reload_if_changed(self) -> None:
        """只有台账 mtime 变了才重读，避免切页和轮询时白刷界面。"""
        try:
            stamp = file_stamp(KiboFarmStore().path)
        except Exception:
            return
        if stamp != self._loaded_stamp:
            self.reload()

    # ── 界面 ───────────────────────────────────────────
    def _build_ui(self):
        overview = QWidget()
        grid = QGridLayout(overview)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(32)
        self.stat_labels: dict[str, QLabel] = {}
        for column, (key, title) in enumerate(
            (
                ("unlocked", "已解锁"),
                ("locked", "未解锁（剪影）"),
                ("pending", "待刷"),
                ("done", "已完成"),
                ("star", "星结奖励剩余可领"),
            )
        ):
            box = QVBoxLayout()
            box.setSpacing(2)
            value = QLabel("-")
            value.setStyleSheet("font-size: 22px; font-weight: 700;")
            caption = QLabel(title)
            caption.setStyleSheet("font-size: 12px;")
            box.addWidget(value)
            box.addWidget(caption)
            grid.addLayout(box, 0, column)
            self.stat_labels[key] = value

        # 操作按钮固定在概览右上角：放在筛选行里会被窗口宽度挤掉
        actions = QHBoxLayout()
        actions.setSpacing(8)
        refresh_button = _PushButton("刷新")
        refresh_button.setToolTip("重新读取台账（本页切回来或停留时也会自动比对刷新）")
        refresh_button.clicked.connect(self.reload)
        report_button = _PushButton("打开未解锁清单")
        report_button.setToolTip("打开扫描任务生成的 user_data/kibo_unlocked_report.txt")
        report_button.clicked.connect(self._open_report)
        for button in (refresh_button, report_button):
            button.setMinimumWidth(96)
            if _PushButton is QPushButton:  # 原生按钮才需要自己描样式
                button.setStyleSheet("QPushButton { color: #e8e8e8; background: #2b2b2f; border: 1px solid #4a4a52; border-radius: 6px; padding: 5px 14px; }")
        actions.addWidget(refresh_button)
        actions.addWidget(report_button)
        grid.setColumnStretch(5, 1)
        grid.addLayout(actions, 0, 5)
        self.add_card("概览", overview)

        filters = QWidget()
        row = QHBoxLayout(filters)
        row.setContentsMargins(0, 0, 0, 0)
        self.element_box = QComboBox()
        self.element_box.addItem("全部属性", "")
        for element in ALL_ELEMENTS:
            self.element_box.addItem(element, element[:-2] if element.endswith("属性") else element)
        self.element_box.currentIndexChanged.connect(self.apply_filter)
        self.status_box = QComboBox()
        for text, value in STATUS_FILTERS:
            self.status_box.addItem(text, value)
        self.status_box.currentIndexChanged.connect(self.apply_filter)
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("搜索编号或名字…")
        self.search_box.textChanged.connect(self.apply_filter)
        self.search_box.setMinimumWidth(170)
        for widget in (self.element_box, self.status_box, self.search_box):
            row.addWidget(widget)
        row.addStretch(1)
        self.add_card("筛选", filters)

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMinimumHeight(430)
        self.add_card("清单", self.table)

        self.footer = QLabel("")
        self.footer.setWordWrap(True)
        self.add_widget(self.footer)

    # ── 数据 ───────────────────────────────────────────
    def reload(self):
        try:
            store = KiboFarmStore()
        except Exception as exc:  # 台账损坏不应该把页面搞崩
            self.store = None
            self._loaded_stamp = None
            self.footer.setText("读取台账失败：" + str(exc))
            return

        self.store = store
        entries = list(store.entries.values())
        if self.catalog.available:
            for entry in entries:
                info = self.catalog.get(entry.no)
                if info is None:
                    continue
                if not entry.name:
                    entry.name = info.name
                if not entry.elements:
                    entry.elements = info.elements_text
        entries.sort(key=sort_key)
        self.entries = entries

        stats = count_stats(entries)
        for key, value in stats.items():
            self.stat_labels[key].setText(str(value))
        self.apply_filter()

        path = store.path
        stamp_value = file_stamp(path)
        if stamp_value:
            tail = "最后写入 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp_value))
        else:
            tail = "尚无数据，先跑一次「图鉴扫描待刷奇波」"
        self._loaded_stamp = stamp_value
        catalog_text = (
            "内置图鉴 " + str(self.catalog.count) + " 条"
            if self.catalog.available
            else "内置图鉴不可用（" + (self.catalog.error or "未知原因") + "）"
        )
        self.footer.setText("数据文件：" + str(path) + "｜" + tail + "｜" + catalog_text)

    def apply_filter(self):
        rows = filter_entries(
            self.entries,
            element=self.element_box.currentData() or "",
            status=self.status_box.currentData() or "",
            keyword=self.search_box.text(),
        )
        self._fill(rows)

    def _fill(self, rows):
        table = self.table
        table.setSortingEnabled(False)
        table.setRowCount(len(rows))
        for row, (entry, label) in enumerate(rows):
            if not entry.unlocked:
                task_text = "—"
            elif entry.skill_done:
                task_text = "已完成"
            else:
                task_text = str(entry.skill_current) + "/" + str(entry.skill_target)
            star_text = "—" if entry.star_reward_remaining < 0 else str(entry.star_reward_remaining)
            info = self.catalog.get(entry.no) if self.catalog.available else None
            values = (
                entry.no,
                entry.name or "（未识别）",
                entry.elements or entry.element or "—",
                (info.maps_text if info else "") or "—",
                task_text,
                star_text,
                label,
                (entry.updated_at or "")[:16].replace("T", " "),
            )
            for column, text in enumerate(values):
                item = _SortItem(str(text)) if column == 0 else QTableWidgetItem(str(text))
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if column >= 4:
                    item.setTextAlignment(Qt.AlignCenter)
                table.setItem(row, column, item)
        table.setSortingEnabled(True)
        table.resizeColumnsToContents()

    def _open_report(self):
        base = self.store.path.parent if self.store is not None else Path.cwd() / "user_data"
        path = base / "kibo_unlocked_report.txt"
        if not path.is_file():
            self.footer.setText("还没有未解锁清单：" + str(path) + "（跑一次「图鉴扫描待刷奇波」会生成）")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
