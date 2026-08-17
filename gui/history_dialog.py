from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox, QMessageBox
import pyqtgraph as pg


class HistoryDialog(QDialog):
    def __init__(self, card, points, parent=None):
        super().__init__(parent)
        self.card = card
        self.points = points or []
        self.setWindowTitle(f"📊 История — {card.symbol} ({card.card_id})")
        self.resize(1050, 650)
        self.setStyleSheet("QDialog{background:#0a1520;color:#d8e2ef;} QLabel{color:#d8e2ef;} QPushButton,QComboBox{background:#1a2a3a;color:#d8e2ef;border:1px solid #2a4a6a;padding:6px;border-radius:5px;}")
        self._setup()

    def _setup(self):
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.info = QLabel(self._summary())
        top.addWidget(self.info)
        top.addStretch()
        top.addWidget(QLabel("Масштаб:"))
        self.speed = QComboBox(); self.speed.addItems(["1 сек", "5 сек", "10 сек"]); self.speed.setCurrentText("1 сек")
        top.addWidget(self.speed)
        self.play = QPushButton("▶ Воспроизвести")
        self.play.clicked.connect(self._play)
        top.addWidget(self.play)
        layout.addLayout(top)

        self.plot = pg.PlotWidget(background="#0d1a2b")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        # Keep percentage units exactly as percentages (no SI-prefix conversion).
        self.plot.getAxis('left').enableAutoSIPrefix(False)
        self.plot.setLabel('left', 'Spread', units='%')
        self.plot.setLabel('bottom', 'Seconds')
        layout.addWidget(self.plot)
        self._draw()

    def _summary(self):
        if not self.points:
            return f"{self.card.symbol} • История пока пустая"
        first, last = self.points[0], self.points[-1]
        duration = max(0, int(last[0] - first[0]))
        return f"{self.card.symbol} • {len(self.points)} точек • {duration} сек • {self.card.long_exchange} LONG / {self.card.short_exchange} SHORT"

    def _draw(self):
        self.plot.clear()
        if not self.points:
            self.plot.setTitle("Нет сохранённых данных")
            return
        t0 = self.points[0][0]
        x = [p[0] - t0 for p in self.points]
        # Keep the signed spread exactly as used by the trading strategy.
        # This lets the history show both negative -> positive and positive -> negative moves.
        y = [float(p[2]) for p in self.points]
        self.plot.plot(
            x, y, pen=pg.mkPen('#00d9ff', width=2),
            symbol='o', symbolSize=5,
            symbolBrush='#00d9ff',
            symbolPen=pg.mkPen('#ffffff', width=1)
        )
        open_level = float(getattr(self.card.settings, 'open_spread', 0.0) or 0.0)
        close_level = float(getattr(self.card.settings, 'close_spread', 0.0) or 0.0)
        side = getattr(self.card.side, 'value', str(self.card.side)).lower()
        if side == 'short':
            open_level = -abs(open_level)
            close_level = -abs(close_level)
            self.plot.addLine(y=open_level, pen=pg.mkPen('#00c853', style=Qt.DashLine, width=1))
            self.plot.addLine(y=close_level, pen=pg.mkPen('#ffa726', style=Qt.DashLine, width=1))
        elif side == 'auto':
            for level in (abs(open_level), -abs(open_level)):
                self.plot.addLine(y=level, pen=pg.mkPen('#00c853', style=Qt.DashLine, width=1))
            for level in (abs(close_level), -abs(close_level)):
                self.plot.addLine(y=level, pen=pg.mkPen('#ffa726', style=Qt.DashLine, width=1))
        else:
            self.plot.addLine(y=open_level, pen=pg.mkPen('#00c853', style=Qt.DashLine, width=1))
            self.plot.addLine(y=close_level, pen=pg.mkPen('#ffa726', style=Qt.DashLine, width=1))
        self.plot.setTitle(f"{self.card.symbol} — посекундный Spread")

    def _play(self):
        QMessageBox.information(self, "Воспроизведение", "История сохранена с шагом 1 секунда. Для детального разбора используйте точки на графике и масштаб окна.")
