# gui/cards/spread_chart.py

import math
from collections import deque

import pyqtgraph as pg

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel


class HalfPercentAxis(pg.AxisItem):
    """
    Ось Y только с нормальными делениями:

    -2.0%
    -1.5%
    -1.0%
    -0.5%
     0.0%
    +0.5%
    +1.0%
    +1.5%
    +2.0%
    """

    def tickValues(self, minVal, maxVal, size):
        step = 0.5

        start = math.ceil(minVal / step) * step

        values = []
        value = start

        while value <= maxVal + 0.000001:
            values.append(value)
            value += step

        return [(step, values)]

    def tickStrings(self, values, scale, spacing):
        result = []

        for value in values:
            if abs(value) < 0.000001:
                result.append("0.0%")
            else:
                result.append(f"{value:+.1f}%")

        return result


class SpreadChart(QWidget):
    """
    График арбитражного SPREAD.

    LONG:
        Entry = +Open Spread
        Close = +Close Spread

    SHORT:
        Entry = -Open Spread
        Close = -Close Spread

    AUTO:
        Uses the signed spread and follows the active direction.

    На графике показывается только SPREAD.
    Цены Bid/Ask отдельно остаются в карточке.
    """

    def __init__(self, parent=None, max_points=300):
        super().__init__(parent)

        self.max_points = max_points

        self.x = deque(maxlen=max_points)
        self.spread_data = deque(maxlen=max_points)

        self.counter = 0

        # ======================================================
        # РЕЖИМ
        # ======================================================

        self.mode = "LONG"

        # ======================================================
        # ТЕКУЩЕЕ ЗНАЧЕНИЕ
        # ======================================================

        self.current_spread = 0.0

        # ======================================================
        # НАСТРОЙКИ
        # ======================================================

        self.open_spread = 0.7
        self.close_spread = 0.2
        self.stop_loss = 0.0

        # ======================================================
        # УРОВНИ ГРАФИКА
        # ======================================================

        self.entry_value = None
        self.close_value = None
        self.sl_value = None

        # ======================================================
        # СТАТИСТИКА
        # ======================================================

        self.spread_min = 0.0
        self.spread_max = 0.0
        self.spread_avg = 0.0

        self._setup_ui()

    # ==========================================================
    # UI
    # ==========================================================

    def _setup_ui(self):

        layout = QVBoxLayout(self)

        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ======================================================
        # HEADER
        # ======================================================

        header = QWidget()
        header.setFixedHeight(34)

        header_layout = QHBoxLayout(header)

        header_layout.setContentsMargins(
            10,
            2,
            10,
            2
        )

        header_layout.setSpacing(12)

        # MODE

        self.mode_label = QLabel("LONG")

        self.mode_label.setStyleSheet(
            """
            color: #00e676;
            font-size: 11px;
            font-weight: bold;
            """
        )

        header_layout.addWidget(self.mode_label)

        # CURRENT SPREAD

        self.spread_label = QLabel(
            "Spread: +0.000%"
        )

        self.spread_label.setStyleSheet(
            """
            color: #00d9ff;
            font-size: 15px;
            font-weight: bold;
            """
        )

        header_layout.addWidget(
            self.spread_label
        )

        # MIN

        self.min_label = QLabel(
            "Min: 0.000%"
        )

        # MAX

        self.max_label = QLabel(
            "Max: 0.000%"
        )

        # AVG

        self.avg_label = QLabel(
            "Avg: 0.000%"
        )

        for label in (
            self.min_label,
            self.max_label,
            self.avg_label
        ):
            label.setStyleSheet(
                """
                color: #8292a8;
                font-size: 10px;
                """
            )

            header_layout.addWidget(label)

        header_layout.addStretch()

        # LIVE

        self.live_label = QLabel(
            "● LIVE"
        )

        self.live_label.setStyleSheet(
            """
            color: #00e676;
            font-size: 10px;
            font-weight: bold;
            """
        )

        header_layout.addWidget(
            self.live_label
        )

        layout.addWidget(header)

        # ======================================================
        # ГРАФИК
        # ======================================================

        y_axis = HalfPercentAxis(
            orientation="left"
        )

        self.plot = pg.PlotWidget(
            axisItems={
                "left": y_axis
            }
        )

        self.plot.setBackground(
            "#0e1626"
        )

        self.plot.hideButtons()
        self.plot.setMenuEnabled(False)

        # Запрещаем пользователю ломать масштаб мышкой

        self.plot.setMouseEnabled(
            x=False,
            y=False
        )

        self.plot.showGrid(
            x=True,
            y=True,
            alpha=0.12
        )

        # Y axis

        self.plot.getAxis(
            "left"
        ).setTextPen(
            "#8aa0b8"
        )

        self.plot.getAxis(
            "left"
        ).setWidth(58)

        # X axis

        self.plot.getAxis(
            "bottom"
        ).setTextPen(
            "#65758a"
        )

        self.plot.getAxis(
            "bottom"
        ).setStyle(
            showValues=False
        )

        layout.addWidget(
            self.plot
        )

        # ======================================================
        # ЛИНИЯ SPREAD
        # ======================================================

        self.spread_curve = self.plot.plot(
            pen=pg.mkPen(
                "#00d9ff",
                width=2.5
            )
        )

        # ======================================================
        # GLOW ТЕКУЩЕЙ ТОЧКИ
        # ======================================================

        self.spread_glow = pg.ScatterPlotItem(
            size=22,
            brush=pg.mkBrush(
                0,
                217,
                255,
                35
            ),
            pen=pg.mkPen(
                0,
                217,
                255,
                35
            )
        )

        self.plot.addItem(
            self.spread_glow
        )

        # ======================================================
        # ТЕКУЩАЯ ТОЧКА
        # ======================================================

        self.spread_point = pg.ScatterPlotItem(
            size=10,
            brush=pg.mkBrush(
                "#00d9ff"
            ),
            pen=pg.mkPen(
                "#ffffff",
                width=2
            )
        )

        self.plot.addItem(
            self.spread_point
        )

        # ======================================================
        # ЛИНИИ УРОВНЕЙ
        # ======================================================

        self.entry_line = self._create_level(
            "#00e676"
        )

        self.close_line = self._create_level(
            "#ff5252"
        )

        self.sl_line = self._create_level(
            "#ff1744"
        )

        for line in (
            self.entry_line,
            self.close_line,
            self.sl_line
        ):
            self.plot.addItem(line)
            line.hide()

        # ======================================================
        # ТЕКСТ УРОВНЕЙ (смещен вверх)
        # ======================================================

        # Для ENTRY - смещение вверх
        self.entry_text = self._create_text(
            "#00e676",
            offset_y=8
        )

        # Для CLOSE - смещение вверх
        self.close_text = self._create_text(
            "#ff5252",
            offset_y=8
        )

        # Для SL - смещение вверх
        self.sl_text = self._create_text(
            "#ff1744",
            offset_y=8
        )

        for text in (
            self.entry_text,
            self.close_text,
            self.sl_text
        ):
            self.plot.addItem(text)
            text.hide()

        # ======================================================
        # РАЗМЕР
        # ======================================================

        self.setMinimumHeight(
            190
        )

        self.setMaximumHeight(
            260
        )

        self.plot.setYRange(
            -1.0,
            1.0,
            padding=0
        )

        self.plot.setXRange(
            0,
            60,
            padding=0
        )

    # ==========================================================
    # СОЗДАНИЕ ЛИНИИ
    # ==========================================================

    @staticmethod
    def _create_level(color):

        return pg.InfiniteLine(
            pos=0,
            angle=0,
            pen=pg.mkPen(
                color=color,
                width=1.5,
                style=Qt.DashLine
            )
        )

    # ==========================================================
    # СОЗДАНИЕ ТЕКСТА (с возможностью смещения)
    # ==========================================================

    @staticmethod
    def _create_text(color, offset_y=0):

        text = pg.TextItem(
            "",
            color=color,
            anchor=(1, 0.5)
        )

        text.setFont(
            QFont(
                "Segoe UI",
                9,
                QFont.Bold
            )
        )

        # Сохраняем смещение
        text._offset_y = offset_y

        return text

    # ==========================================================
    # MODE
    # ==========================================================

    def set_mode(self, mode: str):

        mode = str(
            mode
        ).upper()

        if mode not in (
            "LONG",
            "SHORT",
            "AUTO"
        ):
            mode = "AUTO"

        self.mode = mode

        self.mode_label.setText(
            mode
        )

        if mode == "LONG":
            color = "#00e676"
        elif mode == "SHORT":
            color = "#ff5252"
        else:
            color = "#00d9ff"
        self.mode_label.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: bold;"
        )

        self._rebuild_levels()

        self._update_y_range()

    # ==========================================================
    # ПОЛУЧЕНИЕ НАСТРОЕК
    # ==========================================================

    def set_settings(
        self,
        open_spread,
        close_spread,
        stop_loss=0.0,
        side=None
    ):
        """
        Вызывается из карточки.

        Например:

        chart.set_settings(
            settings.open_spread,
            settings.close_spread,
            settings.stop_loss,
            card.side.value
        )
        """

        if side is not None:

            self.set_mode(
                side
            )

        self.open_spread = abs(
            float(
                open_spread or 0
            )
        )

        self.close_spread = float(
            close_spread or 0
        )

        self.stop_loss = abs(
            float(
                stop_loss or 0
            )
        )

        self._rebuild_levels()

        self._update_y_range()

    # ==========================================================
    # УРОВНИ
    # ==========================================================

    def _rebuild_levels(self):

        if self.mode == "LONG":
            self.entry_value = self.open_spread
            self.close_value = self.close_spread
        elif self.mode == "SHORT":
            self.entry_value = -self.open_spread
            self.close_value = -abs(self.close_spread)
        else:
            # Auto: show the levels on the currently relevant side of zero.
            sign = -1.0 if self.current_spread < 0 else 1.0
            self.entry_value = sign * self.open_spread
            self.close_value = sign * abs(self.close_spread)

        # ------------------------------------------------------
        # STOP LOSS
        # ------------------------------------------------------

        if (
            self.stop_loss > 0
            and self.entry_value != 0
        ):

            if self.mode == "LONG":

                self.sl_value = (
                    self.entry_value
                    *
                    (
                        1
                        -
                        self.stop_loss / 100
                    )
                )

            else:

                self.sl_value = (
                    self.entry_value
                    *
                    (
                        1
                        +
                        self.stop_loss / 100
                    )
                )

        else:

            self.sl_value = None

        self._set_level(
            self.entry_line,
            self.entry_text,
            self.entry_value,
            "ENTRY"
        )

        self._set_level(
            self.close_line,
            self.close_text,
            self.close_value,
            "CLOSE"
        )

        self._set_level(
            self.sl_line,
            self.sl_text,
            self.sl_value,
            "SL"
        )

    # ==========================================================
    # УСТАНОВКА УРОВНЯ
    # ==========================================================

    def _set_level(
        self,
        line,
        text,
        value,
        name
    ):

        if value is None:

            line.hide()
            text.hide()

            return

        line.setValue(
            value
        )

        line.show()

        text.setText(
            f"{name} {value:+.2f}%"
        )

        # Смещаем текст ВВЕРХ относительно линии
        offset = getattr(text, '_offset_y', 8)

        if self.mode == "LONG":
            text_pos = value + offset * 0.02
        else:
            text_pos = value - offset * 0.02

        text.setPos(
            max(
                1,
                self.counter
            ),
            text_pos
        )

        text.show()

    # ==========================================================
    # ДОБАВЛЕНИЕ СПРЕДА
    # ==========================================================

    def add_point(
        self,
        spread: float
    ):
        """
        Сюда передаём current_spread
        из стратегии.

        НИКАКОГО Bid/Ask здесь больше нет.
        """

        try:

            spread = float(
                spread
            )

        except (
            TypeError,
            ValueError
        ):

            return

        self.counter += 1

        self.x.append(
            self.counter
        )

        self.spread_data.append(
            spread
        )

        self.current_spread = (
            spread
        )

        x = list(
            self.x
        )

        y = list(
            self.spread_data
        )

        # Линия

        self.spread_curve.setData(
            x,
            y
        )

        # Точка

        self.spread_point.setData(
            [self.counter],
            [spread]
        )

        # Glow

        self.spread_glow.setData(
            [self.counter],
            [spread]
        )

        # Статистика

        self._update_stats()

        # Текущее значение

        self._update_current()

        # Auto follows the sign of the live signed spread.
        if self.mode == "AUTO":
            self._rebuild_levels()

        # Текст уровней
        self._update_level_positions()

        # Масштаб

        self._update_y_range()

    # ==========================================================
    # COMPATIBILITY
    # ==========================================================

    def add_spread_point(
        self,
        spread
    ):
        self.add_point(
            spread
        )

    # ==========================================================
    # СТАТИСТИКА
    # ==========================================================

    def _update_stats(self):

        if not self.spread_data:
            return

        values = list(
            self.spread_data
        )

        self.spread_min = min(
            values
        )

        self.spread_max = max(
            values
        )

        self.spread_avg = (
            sum(values)
            /
            len(values)
        )

        self.min_label.setText(
            f"Min: {self.spread_min:+.3f}%"
        )

        self.max_label.setText(
            f"Max: {self.spread_max:+.3f}%"
        )

        self.avg_label.setText(
            f"Avg: {self.spread_avg:+.3f}%"
        )

    # ==========================================================
    # ТЕКУЩИЙ SPREAD
    # ==========================================================

    def _update_current(self):

        value = (
            self.current_spread
        )

        if self.mode == "AUTO":
            color = "#00e676" if abs(value) >= self.open_spread else "#00d9ff"
        elif self.mode == "LONG":
            color = "#00e676" if value >= 0 else "#ff5252"
        else:
            color = "#ff5252" if value <= 0 else "#00e676"

        self.spread_label.setText(
            f"Spread: {value:+.3f}%"
        )

        self.spread_label.setStyleSheet(
            f"""
            color: {color};
            font-size: 15px;
            font-weight: bold;
            """
        )

    # ==========================================================
    # МАСШТАБ
    # ==========================================================

    def _update_y_range(self):

        values = list(
            self.spread_data
        )

        levels = [
            self.entry_value,
            self.close_value,
            self.sl_value
        ]

        values.extend(
            value
            for value in levels
            if value is not None
        )

        if not values:

            half_range = 1.0

        else:

            max_abs = max(
                abs(value)
                for value in values
            )

            # Минимум ±0.5

            max_abs = max(
                max_abs,
                0.5
            )

            # Округляем к 0.5

            half_range = (
                math.ceil(
                    max_abs / 0.5
                )
                * 0.5
            )

            # Дополнительный запас

            half_range += 0.5

        # ------------------------------------------------------
        # ВСЕГДА СИММЕТРИЧНО ОТНОСИТЕЛЬНО НУЛЯ
        # ------------------------------------------------------

        self.plot.setYRange(
            -half_range,
            half_range,
            padding=0
        )

        # X

        if self.counter <= 1:

            self.plot.setXRange(
                0,
                60,
                padding=0
            )

        else:

            self.plot.setXRange(
                max(
                    0,
                    self.counter - 80
                ),
                max(
                    80,
                    self.counter + 3
                ),
                padding=0
            )

    # ==========================================================
    # ПОЗИЦИИ ПОДПИСЕЙ
    # ==========================================================

    def _update_level_positions(self):

        x = max(
            1,
            self.counter
        )

        offset = 8

        for text, value in (
            (
                self.entry_text,
                self.entry_value
            ),
            (
                self.close_text,
                self.close_value
            ),
            (
                self.sl_text,
                self.sl_value
            )
        ):

            if value is not None:

                if self.mode == "LONG":
                    text_pos = value + offset * 0.02
                else:
                    text_pos = value - offset * 0.02

                text.setPos(
                    x,
                    text_pos
                )

    # ==========================================================
    # СТАРЫЙ API
    # ==========================================================

    def set_entry(
        self,
        value,
        price=None
    ):

        self.entry_value = float(
            value
        )

        self.entry_line.setValue(
            self.entry_value
        )

        self.entry_line.show()

        self.entry_text.setText(
            f"ENTRY {self.entry_value:+.2f}%"
        )

        self.entry_text.show()

        self._update_y_range()

    def set_exit(
        self,
        value,
        price=None
    ):

        self.close_value = float(
            value
        )

        self.close_line.setValue(
            self.close_value
        )

        self.close_line.show()

        self.close_text.setText(
            f"CLOSE {self.close_value:+.2f}%"
        )

        self.close_text.show()

        self._update_y_range()

    def set_close(
        self,
        value
    ):

        value = float(
            value
        )

        if self.mode == "SHORT":

            self.close_value = -abs(
                value
            )

        else:

            self.close_value = value

        self.close_line.setValue(
            self.close_value
        )

        self.close_line.show()

        self.close_text.setText(
            f"CLOSE {self.close_value:+.2f}%"
        )

        self.close_text.show()

        self._update_y_range()

    def set_sl(
        self,
        value
    ):

        value = abs(
            float(value)
        )

        if self.entry_value is None:
            return

        if self.mode == "LONG":

            self.sl_value = (
                self.entry_value
                *
                (
                    1
                    -
                    value / 100
                )
            )

        else:

            self.sl_value = (
                self.entry_value
                *
                (
                    1
                    +
                    value / 100
                )
            )

        self.sl_line.setValue(
            self.sl_value
        )

        self.sl_line.show()

        self.sl_text.setText(
            f"SL {self.sl_value:+.2f}%"
        )

        self.sl_text.show()

        self._update_y_range()

    # ==========================================================
    # CLEAR
    # ==========================================================

    def clear(self):

        self.x.clear()
        self.spread_data.clear()

        self.counter = 0

        self.current_spread = 0.0

        self.spread_min = 0.0
        self.spread_max = 0.0
        self.spread_avg = 0.0

        self.spread_curve.clear()
        self.spread_point.clear()
        self.spread_glow.clear()

        for item in (
            self.entry_line,
            self.close_line,
            self.sl_line
        ):
            item.hide()

        for item in (
            self.entry_text,
            self.close_text,
            self.sl_text
        ):
            item.hide()

        self.entry_value = None
        self.close_value = None
        self.sl_value = None

        self.spread_label.setText(
            "Spread: +0.000%"
        )

        self.min_label.setText(
            "Min: 0.000%"
        )

        self.max_label.setText(
            "Max: 0.000%"
        )

        self.avg_label.setText(
            "Avg: 0.000%"
        )

        self.plot.setYRange(
            -1.0,
            1.0,
            padding=0
        )

        self.plot.setXRange(
            0,
            60,
            padding=0
        )