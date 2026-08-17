# gui/pair_finder_dialog.py
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QObject, QThread, Signal, Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit,
    QComboBox, QPushButton, QTableWidget, QTableWidgetItem,
    QMessageBox, QHeaderView, QDoubleSpinBox, QDialogButtonBox,
)
import pyqtgraph as pg


def _server_url() -> str:
    return os.getenv("HISTORY_SERVER_URL", "http://82.114.226.11:8000").rstrip("/")


def _get_json(path: str, params: dict) -> dict:
    url = f"{_server_url()}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as response:
        return json.loads(response.read().decode("utf-8"))


class ApiWorker(QObject):
    finished = Signal(object)
    error = Signal(str)

    def __init__(self, path: str, params: dict):
        super().__init__()
        self.path = path
        self.params = params

    def run(self):
        try:
            self.finished.emit(_get_json(self.path, self.params))
        except Exception as exc:
            self.error.emit(str(exc))


class PairDetailsDialog(QDialog):
    def __init__(self, result: dict, from_dt: datetime, to_dt: datetime,
                 low: float, high: float, parent=None):
        super().__init__(parent)
        self.result = result
        self.from_dt = from_dt
        self.to_dt = to_dt
        self.low = low
        self.high = high
        self.setWindowTitle(
            f"Подробнее — {result['symbol']} — "
            f"{result['exchange1'].upper()} ↔ {result['exchange2'].upper()}"
        )
        self.resize(1250, 780)
        self.setStyleSheet("""
            QDialog { background:#0a1520; color:#d8e2ef; }
            QLabel { color:#d8e2ef; }
            QPushButton,QComboBox,QLineEdit {
                background:#1a2a3a; color:#d8e2ef;
                border:1px solid #2a4a6a; padding:6px; border-radius:5px;
            }
            QTableWidget {
                background:#0d1a2b; color:#d8e2ef;
                gridline-color:#26384c;
                border:1px solid #26384c;
            }
            QHeaderView::section {
                background:#1a2a3a; color:#d8e2ef; padding:6px;
            }
        """)
        self.thread = None
        self._setup()
        self._load()

    def _setup(self):
        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel(
            f"<b>{self.result['symbol']}</b>  "
            f"{self.result['exchange1'].upper()} ↔ "
            f"{self.result['exchange2'].upper()}"
        ))
        top.addWidget(QLabel(
            f"Возможностей: <b>{self.result['opportunities']}</b>"
        ))
        top.addWidget(QLabel(
            f"Max: <b>{self.result['max_spread']:.3f}%</b>"
        ))
        top.addWidget(QLabel(
            f"Avg: <b>{self.result['avg_abs_spread']:.3f}%</b>"
        ))
        top.addStretch()
        layout.addLayout(top)

        self.status = QLabel("Загрузка посекундной истории...")
        layout.addWidget(self.status)

        self.plot = pg.PlotWidget(background="#0d1a2b")
        self.plot.showGrid(x=True, y=True, alpha=0.22)
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        self.plot.setLabel("left", "Spread", units="%")
        self.plot.setLabel("bottom", "Seconds from start")
        layout.addWidget(self.plot, 4)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["№", "Вход", "Выход", "Max", "Длительность"]
        )
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 2)

        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        layout.addWidget(close, alignment=Qt.AlignRight)

    def _load(self):
        params = {
            "symbol": self.result["symbol"],
            "from": self.from_dt.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "to": self.to_dt.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "exchange1": self.result["exchange1"],
            "exchange2": self.result["exchange2"],
        }
        self.thread = QThread(self)
        self.worker = ApiWorker("/v1/spread-history", params)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.finished.connect(self._loaded)
        self.worker.error.connect(self._failed)
        self.worker.finished.connect(self.thread.quit)
        self.worker.error.connect(self.thread.quit)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.start()

    def _failed(self, message: str):
        self.status.setText("Ошибка загрузки истории")
        QMessageBox.warning(
            self, "Ошибка сервера",
            f"Не удалось получить историю:\n{message}\n\n"
            f"Сервер: {_server_url()}"
        )

    def _loaded(self, data: dict):
        series = data.get("series", [])
        self.status.setText(f"Получено {len(series):,} посекундных точек")
        self.plot.clear()

        if not series:
            self.plot.setTitle("Нет истории для выбранной пары")
            return

        t0 = None
        x, y = [], []
        for item in series:
            try:
                dt = datetime.fromisoformat(
                    str(item["ts"]).replace("Z", "+00:00")
                )
                ts = dt.timestamp()
                if t0 is None:
                    t0 = ts
                x.append(ts - t0)
                y.append(float(item["spread_pct"]))
            except (KeyError, TypeError, ValueError):
                continue

        if not x:
            return

        self.plot.plot(
            x, y,
            pen=pg.mkPen("#00d9ff", width=2),
            connect="finite",
        )
        self.plot.addLine(
            y=self.low,
            pen=pg.mkPen("#ff5252", style=Qt.DashLine, width=1)
        )
        self.plot.addLine(
            y=self.high,
            pen=pg.mkPen("#00c853", style=Qt.DashLine, width=1)
        )
        self.plot.setTitle(
            f"{self.result['symbol']} — "
            f"{self.result['exchange1'].upper()} ↔ "
            f"{self.result['exchange2'].upper()} — 1 сек"
        )

        opportunities = self._find_opportunities(
            list(zip(x, y)), self.low, self.high
        )
        self.table.setRowCount(len(opportunities))
        for row, op in enumerate(opportunities, 1):
            self.table.setItem(row - 1, 0, QTableWidgetItem(str(row)))
            self.table.setItem(
                row - 1, 1, QTableWidgetItem(self._fmt_sec(op["entry"]))
            )
            self.table.setItem(
                row - 1, 2, QTableWidgetItem(self._fmt_sec(op["exit"]))
            )
            self.table.setItem(
                row - 1, 3,
                QTableWidgetItem(f"{op['peak']:+.3f}%")
            )
            self.table.setItem(
                row - 1, 4,
                QTableWidgetItem(self._duration(op["duration"]))
            )

    @staticmethod
    def _find_opportunities(points, low, high):
        """Show only COMPLETE low<->high threshold crossings.

        Entering -1% and returning to -0.9% is not a completed opportunity.
        For low=-1% and high=+1%, the pair must cross from one boundary to the
        opposite boundary. The same rule works in the opposite direction.
        """
        if low > high:
            low, high = high, low

        result = []
        state = None
        entry = peak = None

        for ts, value in points:
            value = float(value)

            if state is None:
                if value <= low:
                    state, entry, peak = "below", ts, value
                elif value >= high:
                    state, entry, peak = "above", ts, value
                continue

            if state == "below":
                peak = min(peak, value)
                if value >= high:
                    result.append({
                        "entry": entry,
                        "exit": ts,
                        "peak": peak,
                        "duration": ts - entry,
                    })
                    state = entry = peak = None
            else:
                peak = max(peak, value)
                if value <= low:
                    result.append({
                        "entry": entry,
                        "exit": ts,
                        "peak": peak,
                        "duration": ts - entry,
                    })
                    state = entry = peak = None

        # An unfinished crossing at the end of history is intentionally not
        # shown as an opportunity.
        return result

    @staticmethod
    def _fmt_sec(seconds):
        return f"{int(seconds // 3600):02d}:{int(seconds % 3600 // 60):02d}:{int(seconds % 60):02d}"

    @staticmethod
    def _duration(seconds):
        seconds = int(max(0, seconds))
        return f"{seconds // 3600}ч {(seconds % 3600) // 60}м {seconds % 60}с"


class PairFinderDialog(QDialog):
    """GUI-only client for the server-side pair analysis endpoint."""

    def __init__(self, terminal=None, parent=None):
        # main_window opens the dialog as PairFinderDialog(self.terminal, self).
        # The dialog itself uses the HTTP history server, but keep the terminal
        # argument for compatibility with MainWindow and future extensions.
        self.terminal = terminal
        super().__init__(parent)
        self.setWindowTitle("🔎 Подбор пар — анализ на сервере")
        self.resize(1200, 720)
        self.setStyleSheet("""
            QDialog { background:#0a1520; color:#d8e2ef; }
            QLabel { color:#d8e2ef; }
            QLineEdit,QComboBox,QDoubleSpinBox {
                background:#1a2a3a; color:#d8e2ef;
                border:1px solid #26384c; padding:6px; border-radius:5px;
            }
            QPushButton {
                background:#2a4a6a; color:white;
                border:none; padding:8px 14px; border-radius:5px;
                font-weight:bold;
            }
            QPushButton:hover { background:#3a6a8a; }
            QPushButton:disabled { background:#1a2a3a; color:#667788; }
            QTableWidget {
                background:#0d1a2b; color:#d8e2ef;
                gridline-color:#26384c; border:1px solid #26384c;
            }
            QHeaderView::section {
                background:#1a2a3a; color:#d8e2ef; padding:7px;
            }
        """)
        self.thread = None
        self._setup()

    def _setup(self):
        layout = QVBoxLayout(self)
        controls = QGridLayout()
        controls.setSpacing(8)

        controls.addWidget(QLabel("Спред от:"), 0, 0)
        self.low = QDoubleSpinBox()
        self.low.setRange(-100, 100)
        self.low.setDecimals(3)
        self.low.setSingleStep(0.1)
        self.low.setValue(-1.0)
        self.low.setSuffix(" %")
        controls.addWidget(self.low, 0, 1)

        controls.addWidget(QLabel("Спред до:"), 0, 2)
        self.high = QDoubleSpinBox()
        self.high.setRange(-100, 100)
        self.high.setDecimals(3)
        self.high.setSingleStep(0.1)
        self.high.setValue(1.0)
        self.high.setSuffix(" %")
        controls.addWidget(self.high, 0, 3)

        controls.addWidget(QLabel("Время анализа:"), 1, 0)
        self.analysis = QComboBox()
        self.analysis.addItem("12 часов", 12)
        self.analysis.addItem("1 сутки", 24)
        self.analysis.addItem("2 суток", 48)
        controls.addWidget(self.analysis, 1, 1)

        controls.addWidget(QLabel("Период:"), 1, 2)
        self.period = QComboBox()
        for text, seconds in [
            ("5 мин", 300), ("10 мин", 600), ("30 мин", 1800),
            ("1 час", 3600), ("2 часа", 7200), ("3 часа", 10800),
            ("4 часа", 14400), ("5 часов", 18000), ("6 часов", 21600),
        ]:
            self.period.addItem(text, seconds)
        controls.addWidget(self.period, 1, 3)

        self.find_btn = QPushButton("🔎 НАЙТИ ЛУЧШИЕ ПАРЫ")
        self.find_btn.clicked.connect(self._find)
        controls.addWidget(self.find_btn, 0, 4, 2, 1)

        controls.addWidget(QLabel(f"Сервер: {_server_url()}"), 2, 0, 1, 4)
        layout.addLayout(controls)

        self.status = QLabel("Задай диапазон и запусти анализ.")
        layout.addWidget(self.status)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "Пара", "Биржа 1", "Биржа 2", "Возможностей",
            "Max", "Avg", "Средняя длительность", "Подробнее"
        ])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.setSortingEnabled(True)
        # Single click on the symbol copies it to the system clipboard.
        self.table.cellClicked.connect(self._copy_symbol)
        layout.addWidget(self.table)

    def _find(self):
        if self.low.value() >= self.high.value():
            QMessageBox.warning(
                self, "Ошибка",
                "«Спред от» должен быть меньше «Спред до»."
            )
            return

        hours = int(self.analysis.currentData())
        interval = int(self.period.currentData())
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=hours)

        params = {
            "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "interval_seconds": interval,
            "low": self.low.value(),
            "high": self.high.value(),
            "limit": 100,
        }

        self.find_btn.setEnabled(False)
        self.status.setText("Сервер анализирует все монеты и пары бирж...")
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)

        self.thread = QThread(self)
        self.worker = ApiWorker("/v1/pair-analysis", params)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.finished.connect(self._loaded)
        self.worker.error.connect(self._failed)
        self.worker.finished.connect(self.thread.quit)
        self.worker.error.connect(self.thread.quit)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.start()

    def _failed(self, message: str):
        self.find_btn.setEnabled(True)
        self.status.setText("Ошибка запроса.")
        QMessageBox.warning(
            self, "Ошибка сервера",
            f"Не удалось получить подбор пар:\n{message}\n\n"
            f"Проверь сервер: {_server_url()}"
        )

    def _loaded(self, data: dict):
        self.find_btn.setEnabled(True)
        results = data.get("results", [])
        self._from_dt = datetime.fromisoformat(
            data["from"].replace("Z", "+00:00")
        )
        self._to_dt = datetime.fromisoformat(
            data["to"].replace("Z", "+00:00")
        )
        self.status.setText(
            f"Найдено комбинаций: {len(results)}. "
            f"Анализ выполнен сервером."
        )
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(results))

        for row, result in enumerate(results):
            values = [
                result.get("symbol", ""),
                result.get("exchange1", "").upper(),
                result.get("exchange2", "").upper(),
                str(result.get("opportunities", 0)),
                f"{float(result.get('max_spread', 0)):+.3f}%",
                f"{float(result.get('avg_abs_spread', 0)):.3f}%",
                self._duration(float(result.get("avg_duration_sec", 0))),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setToolTip("Нажмите, чтобы скопировать пару в буфер обмена")
                    item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, item)

            btn = QPushButton("Подробнее")
            btn.clicked.connect(
                lambda checked=False, r=result: self._details(r)
            )
            self.table.setCellWidget(row, 7, btn)

        self.table.setSortingEnabled(True)

    def _copy_symbol(self, row: int, column: int):
        """Copy the pair symbol from the first column to the system clipboard."""
        if column != 0 or row < 0:
            return

        item = self.table.item(row, 0)
        if item is None:
            return

        symbol = item.text().strip()
        if not symbol:
            return

        QApplication.clipboard().setText(symbol)
        self.status.setText(f"Скопировано в буфер: {symbol}")

    def _details(self, result):
        dlg = PairDetailsDialog(
            result, self._from_dt, self._to_dt,
            self.low.value(), self.high.value(), self
        )
        dlg.exec()

    @staticmethod
    def _duration(seconds):
        seconds = int(max(0, seconds))
        return f"{seconds // 3600}ч {(seconds % 3600) // 60}м {seconds % 60}с"
