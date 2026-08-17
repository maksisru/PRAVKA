# gui/cards/arbitrage_card.py

from datetime import datetime
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QComboBox, QGroupBox,
    QGridLayout, QTabWidget, QWidget, QScrollArea
)
from PySide6.QtGui import QFont

from models.card_data import CardData, CardStatus, CardSide
from gui.cards.spread_chart import SpreadChart


class ArbitrageCard(QFrame):
    """GUI карточка арбитража с полными настройками и профессиональным графиком"""
    
    # Сигналы для взаимодействия с терминалом
    remove_requested = Signal(str)
    start_requested = Signal(str)
    stop_requested = Signal(str)
    restart_requested = Signal(str)
    settings_changed = Signal(str, dict)
    history_toggle_requested = Signal(str, bool)
    history_view_requested = Signal(str)
    
    def __init__(self, card_data: CardData, parent=None):
        super().__init__(parent)
        
        self.card_data = card_data
        self.card_id = card_data.card_id
        self._is_closing = False
        self._last_entry = 0.0
        self._last_close = 0.0
        self._last_open = 0.0
        self._last_close_level = 0.0
        
        # Настройка UI
        self._setup_ui()
        
        # Загрузка настроек
        self._load_settings()
        
        # Первоначальное обновление
        self.update_view()
        
        # Funding countdown is cheap and updates independently once per second.
        # Full-card redraws are driven by coalesced WebSocket updates in MainWindow.
        self.funding_timer = QTimer(self)
        self.funding_timer.timeout.connect(self._update_funding_tick)
        self.funding_timer.start(1000)
    
    # ==========================================================
    # UI ПОСТРОЕНИЕ
    # ==========================================================
    
    def _setup_ui(self):
        """Построение интерфейса карточки"""
        self.setObjectName("ArbitrageCard")
        self.setStyleSheet("""
            QFrame#ArbitrageCard {
                background: #0d1a2b;
                border: 1px solid #1a2a3a;
                border-radius: 10px;
                padding: 10px;
                min-width: 440px;
                max-width: 480px;
            }
            QFrame#ArbitrageCard:hover {
                border-color: #2a4a6a;
            }
            QLabel {
                color: #d8e2ef;
            }
            QGroupBox {
                color: #d8e2ef;
                border: 1px solid #1a2a3a;
                border-radius: 6px;
                margin-top: 8px;
                font-weight: bold;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px 0 5px;
                color: #8899aa;
            }
            QLineEdit {
                background: #1a2a3a;
                color: #d8e2ef;
                border: 1px solid #26384c;
                border-radius: 4px;
                padding: 4px 6px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border-color: #3a6a8a;
            }
            QComboBox {
                background: #1a2a3a;
                color: #d8e2ef;
                border: 1px solid #26384c;
                border-radius: 4px;
                padding: 4px 6px;
                font-size: 12px;
            }
            QComboBox:hover {
                border-color: #3a6a8a;
            }
            QComboBox::drop-down {
                border: none;
            }
            QComboBox QAbstractItemView {
                background: #1a2a3a;
                color: #d8e2ef;
                selection-background-color: #2a4a6a;
            }
            QPushButton {
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 12px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                opacity: 0.8;
            }
            QPushButton:disabled {
                opacity: 0.3;
            }
            QTabWidget::pane {
                background: transparent;
                border: none;
            }
            QTabBar::tab {
                background: #1a2a3a;
                color: #8899aa;
                padding: 6px 14px;
                border: none;
                border-radius: 4px 4px 0 0;
                margin-right: 2px;
                font-size: 12px;
            }
            QTabBar::tab:selected {
                background: #2a4a6a;
                color: #d8e2ef;
            }
            QTabBar::tab:hover {
                background: #2a3a4a;
            }
        """)
        
        # Основной layout
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(8)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        # Заголовок
        self._build_header(main_layout)
        
        # Вкладки
        self._build_tabs(main_layout)
        
        # Кнопки управления
        self._build_controls(main_layout)
        
        # Статус
        self._build_status(main_layout)
    
    def _build_header(self, layout):
        """Заголовок карточки"""
        header = QHBoxLayout()
        header.setSpacing(10)
        
        # Символ
        self.symbol_label = QLabel(self.card_data.symbol)
        self.symbol_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #d8e2ef;")
        self.symbol_label.setFixedWidth(90)
        
        # Статусный индикатор (точка)
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color: #8899aa; font-size: 18px;")
        self.status_dot.setFixedWidth(20)
        
        # Текст статуса
        self.status_text = QLabel("Waiting")
        self.status_text.setStyleSheet("color: #8899aa; font-size: 13px; font-weight: bold;")
        self.status_text.setFixedWidth(80)
        
        # Биржи
        self.exchange_label = QLabel(
            f"{self.card_data.long_exchange} ↔ {self.card_data.short_exchange}"
        )
        self.exchange_label.setStyleSheet("color: #556677; font-size: 11px;")
        self.exchange_label.setAlignment(Qt.AlignCenter)
        
        # Кнопка удаления
        self.remove_btn = QPushButton("✕")
        self.remove_btn.setFixedSize(30, 30)
        self.remove_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #556677;
                font-size: 18px;
                padding: 0px;
            }
            QPushButton:hover {
                color: #ff5252;
                background: rgba(255, 82, 82, 0.1);
            }
        """)
        self.remove_btn.clicked.connect(lambda: self.remove_requested.emit(self.card_id))
        
        header.addWidget(self.symbol_label)
        header.addWidget(self.status_dot)
        header.addWidget(self.status_text)
        header.addStretch()
        header.addWidget(self.exchange_label)
        header.addWidget(self.remove_btn)
        
        layout.addLayout(header)
    
    def _build_tabs(self, layout):
        """Вкладки карточки"""
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet("""
            QTabWidget::pane {
                background: transparent;
                border: none;
                padding-top: 6px;
            }
        """)
        
        # Вкладка 1: Основная информация
        self.tabs.addTab(self._build_main_tab(), "📊 Main")
        
        # Вкладка 2: Настройки
        self.tabs.addTab(self._build_settings_tab(), "⚙️ Settings")
        
        # Вкладка 3: Статистика
        self.tabs.addTab(self._build_stats_tab(), "📈 Stats")
        
        layout.addWidget(self.tabs)
    
    def _build_main_tab(self):
        """Основная вкладка с данными"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)
        
        # Спред
        spread_group = QGroupBox("📈 Spread")
        spread_layout = QHBoxLayout(spread_group)
        spread_layout.setContentsMargins(12, 8, 12, 8)
        
        self.spread_value = QLabel("0.0000%")
        self.spread_value.setStyleSheet("font-size: 24px; font-weight: bold; color: #d8e2ef;")
        self.spread_value.setFixedWidth(120)
        
        self.spread_abs = QLabel("(0.0000)")
        self.spread_abs.setStyleSheet("color: #8899aa; font-size: 13px;")
        
        spread_layout.addWidget(self.spread_value)
        spread_layout.addWidget(self.spread_abs)
        spread_layout.addStretch()
        
        layout.addWidget(spread_group)
        
        # Цены
        prices_group = QGroupBox("💰 Prices")
        prices_layout = QGridLayout(prices_group)
        prices_layout.setSpacing(6)
        
        # Заголовки
        prices_layout.addWidget(QLabel("Exchange"), 0, 0)
        prices_layout.addWidget(QLabel("Bid"), 0, 1)
        prices_layout.addWidget(QLabel("Ask"), 0, 2)
        
        # Long биржа
        self.long_name_label = QLabel(self.card_data.long_exchange)
        self.long_name_label.setStyleSheet("font-weight: bold; color: #00c853; font-size: 13px;")
        prices_layout.addWidget(self.long_name_label, 1, 0)
        
        self.long_bid_label = QLabel("0.0000")
        self.long_bid_label.setStyleSheet("color: #d8e2ef; font-family: monospace; font-size: 13px;")
        prices_layout.addWidget(self.long_bid_label, 1, 1)
        
        self.long_ask_label = QLabel("0.0000")
        self.long_ask_label.setStyleSheet("color: #d8e2ef; font-family: monospace; font-size: 13px;")
        prices_layout.addWidget(self.long_ask_label, 1, 2)
        
        # Short биржа
        self.short_name_label = QLabel(self.card_data.short_exchange)
        self.short_name_label.setStyleSheet("font-weight: bold; color: #ff5252; font-size: 13px;")
        prices_layout.addWidget(self.short_name_label, 2, 0)
        
        self.short_bid_label = QLabel("0.0000")
        self.short_bid_label.setStyleSheet("color: #d8e2ef; font-family: monospace; font-size: 13px;")
        prices_layout.addWidget(self.short_bid_label, 2, 1)
        
        self.short_ask_label = QLabel("0.0000")
        self.short_ask_label.setStyleSheet("color: #d8e2ef; font-family: monospace; font-size: 13px;")
        prices_layout.addWidget(self.short_ask_label, 2, 2)
        
        prices_layout.setColumnStretch(3, 1)
        
        layout.addWidget(prices_group)

        # Funding
        funding_group = QGroupBox("💸 Funding")
        funding_layout = QGridLayout(funding_group)
        funding_layout.setSpacing(6)
        funding_layout.addWidget(QLabel("Exchange"), 0, 0)
        funding_layout.addWidget(QLabel("Funding"), 0, 1)
        funding_layout.addWidget(QLabel("Interval"), 0, 2)
        funding_layout.addWidget(QLabel("Next"), 0, 3)

        self.long_funding_name_label = QLabel(self.card_data.long_exchange)
        self.long_funding_name_label.setStyleSheet("font-weight: bold; color: #00c853; font-size: 12px;")
        self.long_funding_label = QLabel("+0.0000%")
        self.long_funding_label.setStyleSheet("color: #d8e2ef; font-family: monospace; font-size: 12px;")
        self.long_funding_period_label = QLabel("--")
        self.long_funding_period_label.setStyleSheet("color: #8899aa; font-size: 12px;")
        self.long_funding_next_label = QLabel("--:--:--")
        self.long_funding_next_label.setStyleSheet("color: #8899aa; font-family: monospace; font-size: 12px;")

        for col, w in enumerate((self.long_funding_name_label, self.long_funding_label,
                                 self.long_funding_period_label, self.long_funding_next_label)):
            funding_layout.addWidget(w, 1, col)

        self.short_funding_name_label = QLabel(self.card_data.short_exchange)
        self.short_funding_name_label.setStyleSheet("font-weight: bold; color: #ff5252; font-size: 12px;")
        self.short_funding_label = QLabel("+0.0000%")
        self.short_funding_label.setStyleSheet("color: #d8e2ef; font-family: monospace; font-size: 12px;")
        self.short_funding_period_label = QLabel("--")
        self.short_funding_period_label.setStyleSheet("color: #8899aa; font-size: 12px;")
        self.short_funding_next_label = QLabel("--:--:--")
        self.short_funding_next_label.setStyleSheet("color: #8899aa; font-family: monospace; font-size: 12px;")

        for col, w in enumerate((self.short_funding_name_label, self.short_funding_label,
                                 self.short_funding_period_label, self.short_funding_next_label)):
            funding_layout.addWidget(w, 2, col)

        layout.addWidget(funding_group)

        # Позиция
        pos_group = QGroupBox("📍 Position")
        pos_layout = QGridLayout(pos_group)
        pos_layout.setSpacing(6)
        
        pos_layout.addWidget(QLabel("Entry:"), 0, 0)
        self.entry_label = QLabel("0.0000%")
        self.entry_label.setStyleSheet("color: #d8e2ef; font-size: 13px; font-weight: bold;")
        pos_layout.addWidget(self.entry_label, 0, 1)
        
        pos_layout.addWidget(QLabel("PnL:"), 1, 0)
        self.pnl_label = QLabel("0.00%")
        self.pnl_label.setStyleSheet("color: #d8e2ef; font-size: 13px; font-weight: bold;")
        pos_layout.addWidget(self.pnl_label, 1, 1)
        
        pos_layout.addWidget(QLabel("Time:"), 2, 0)
        self.time_label = QLabel("--:--:--")
        self.time_label.setStyleSheet("color: #8899aa; font-size: 12px; font-family: monospace;")
        pos_layout.addWidget(self.time_label, 2, 1)
        
        pos_layout.addWidget(QLabel("Size:"), 3, 0)
        self.size_label = QLabel("0.00")
        self.size_label.setStyleSheet("color: #8899aa; font-size: 12px; font-family: monospace;")
        pos_layout.addWidget(self.size_label, 3, 1)
        
        pos_layout.setColumnStretch(2, 1)
        
        layout.addWidget(pos_group)
        
        # Профессиональный график спреда
        self.spread_chart = SpreadChart(self)
        layout.addWidget(self.spread_chart)
        
        layout.addStretch()
        return widget
    
    def _build_settings_tab(self):
        """Вкладка настроек"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)
        
        # Группа 1: Основные параметры
        group1 = QGroupBox("📐 Trading Parameters")
        grid1 = QGridLayout(group1)
        grid1.setSpacing(8)
        
        row = 0
        # Side
        grid1.addWidget(QLabel("Side:"), row, 0)
        self.side_combo = QComboBox()
        self.side_combo.addItems(["Auto", "Long", "Short"])
        grid1.addWidget(self.side_combo, row, 1)
        row += 1
        
        # Open Spread
        grid1.addWidget(QLabel("Open Spread:"), row, 0)
        self.open_spread_edit = QLineEdit("0.70")
        self.open_spread_edit.setFixedWidth(65)
        grid1.addWidget(self.open_spread_edit, row, 1)
        grid1.addWidget(QLabel("%"), row, 2)
        
        # Close Spread
        grid1.addWidget(QLabel("Close Spread:"), row, 3)
        self.close_spread_edit = QLineEdit("0.20")
        self.close_spread_edit.setFixedWidth(65)
        grid1.addWidget(self.close_spread_edit, row, 4)
        grid1.addWidget(QLabel("%"), row, 5)
        row += 1
        
        # ==========================================================
        # 🔥 МАРЖА НА ОДНУ НОГУ + ПЛЕЧО
        # ==========================================================
        
        # Margin per leg (USDT)
        grid1.addWidget(QLabel("Margin/Leg:"), row, 0)
        self.order_size_edit = QLineEdit("1.00")
        self.order_size_edit.setFixedWidth(75)
        self.order_size_edit.setStyleSheet("""
            QLineEdit {
                background: #1a2a3a;
                color: #d8e2ef;
                border: 1px solid #26384c;
                border-radius: 4px;
                padding: 4px 6px;
                font-size: 13px;
                font-weight: bold;
            }
        """)
        self.order_size_edit.textChanged.connect(self._update_order_preview)
        grid1.addWidget(self.order_size_edit, row, 1)
        
        # Символ монеты (автоматически обновляется)
        self.order_symbol_label = QLabel("BTC")
        self.order_symbol_label.setStyleSheet("color: #00c853; font-size: 13px; font-weight: bold;")
        grid1.addWidget(self.order_symbol_label, row, 2)
        
        # USDT эквивалент (обновляется автоматически)
        self.order_usdt_label = QLabel("(~$0.00)")
        self.order_usdt_label.setStyleSheet("color: #8899aa; font-size: 12px;")
        grid1.addWidget(self.order_usdt_label, row, 3)
        
        # Leverage (плечо)
        grid1.addWidget(QLabel("Leverage:"), row, 4)
        self.leverage_edit = QLineEdit("5")
        self.leverage_edit.setFixedWidth(45)
        self.leverage_edit.setStyleSheet("""
            QLineEdit {
                background: #1a2a3a;
                color: #d8e2ef;
                border: 1px solid #26384c;
                border-radius: 4px;
                padding: 4px 6px;
                font-size: 13px;
                font-weight: bold;
                text-align: center;
            }
        """)
        self.leverage_edit.textChanged.connect(self._update_order_preview)
        grid1.addWidget(self.leverage_edit, row, 5)
        grid1.addWidget(QLabel("x"), row, 6)
        
        # Итоговая позиция с плечом
        self.position_total_label = QLabel("Позиция: ~$0.00")
        self.position_total_label.setStyleSheet("color: #ffa726; font-size: 13px; font-weight: bold;")
        grid1.addWidget(self.position_total_label, row, 7, 1, 2)
        row += 1
        
        # Max Orders
        grid1.addWidget(QLabel("Max Orders:"), row, 0)
        self.max_orders_edit = QLineEdit("7")
        self.max_orders_edit.setFixedWidth(45)
        grid1.addWidget(self.max_orders_edit, row, 1)
        row += 1
        
        layout.addWidget(group1)
        
        # Группа 2: Подтверждения
        group2 = QGroupBox("⏱️ Confirmations")
        grid2 = QGridLayout(group2)
        grid2.setSpacing(6)
        
        row = 0
        grid2.addWidget(QLabel("Open Confirm:"), row, 0)
        self.open_confirm_edit = QLineEdit("3")
        self.open_confirm_edit.setFixedWidth(45)
        grid2.addWidget(self.open_confirm_edit, row, 1)
        grid2.addWidget(QLabel("ticks"), row, 2)
        
        grid2.addWidget(QLabel("Close Confirm:"), row, 3)
        self.close_confirm_edit = QLineEdit("3")
        self.close_confirm_edit.setFixedWidth(45)
        grid2.addWidget(self.close_confirm_edit, row, 4)
        grid2.addWidget(QLabel("ticks"), row, 5)
        row += 1
        
        grid2.addWidget(QLabel("Open Delay:"), row, 0)
        self.open_delay_edit = QLineEdit("0")
        self.open_delay_edit.setFixedWidth(45)
        grid2.addWidget(self.open_delay_edit, row, 1)
        grid2.addWidget(QLabel("ticks"), row, 2)
        
        grid2.addWidget(QLabel("Close Delay:"), row, 3)
        self.close_delay_edit = QLineEdit("0")
        self.close_delay_edit.setFixedWidth(45)
        grid2.addWidget(self.close_delay_edit, row, 4)
        grid2.addWidget(QLabel("ticks"), row, 5)
        row += 1
        
        layout.addWidget(group2)
        
        # Группа 3: Защита и выход
        group3 = QGroupBox("🛡️ Protection & Exit")
        grid3 = QGridLayout(group3)
        grid3.setSpacing(6)
        
        row = 0
        grid3.addWidget(QLabel("Trailing:"), row, 0)
        self.trailing_edit = QLineEdit("0.30")
        self.trailing_edit.setFixedWidth(65)
        grid3.addWidget(self.trailing_edit, row, 1)
        grid3.addWidget(QLabel("%"), row, 2)
        
        grid3.addWidget(QLabel("Stop Loss:"), row, 3)
        self.stop_loss_edit = QLineEdit("0.00")
        self.stop_loss_edit.setFixedWidth(65)
        grid3.addWidget(self.stop_loss_edit, row, 4)
        grid3.addWidget(QLabel("% (0=off)"), row, 5)
        row += 1
        
        grid3.addWidget(QLabel("Max Hold:"), row, 0)
        self.max_hold_edit = QLineEdit("300")
        self.max_hold_edit.setFixedWidth(65)
        grid3.addWidget(self.max_hold_edit, row, 1)
        grid3.addWidget(QLabel("s"), row, 2)
        
        grid3.addWidget(QLabel("Cooldown:"), row, 3)
        self.cooldown_edit = QLineEdit("10")
        self.cooldown_edit.setFixedWidth(65)
        grid3.addWidget(self.cooldown_edit, row, 4)
        grid3.addWidget(QLabel("s"), row, 5)
        row += 1
        
        layout.addWidget(group3)
        
        # Кнопка сохранения
        save_layout = QHBoxLayout()
        save_layout.addStretch()
        
        self.save_btn = QPushButton("💾 Save Settings")
        self.save_btn.setStyleSheet("""
            QPushButton {
                background: #2a4a6a;
                color: white;
                padding: 8px 24px;
                font-size: 13px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: #3a6a8a;
            }
        """)
        self.save_btn.clicked.connect(self._save_settings)
        save_layout.addWidget(self.save_btn)
        
        layout.addLayout(save_layout)
        layout.addStretch()
        
        return widget
    
    def _build_stats_tab(self):
        """Вкладка статистики"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(6)
        
        # Статистика
        stats_group = QGroupBox("📊 Statistics")
        stats_layout = QGridLayout(stats_group)
        stats_layout.setSpacing(8)
        
        stats_data = [
            ("Total Trades", "trades", "0"),
            ("Winning", "winning", "0"),
            ("Losing", "losing", "0"),
            ("Win Rate", "winrate", "0%"),
            ("Total PnL", "total_pnl", "0.00%"),
            ("Max Profit", "max_profit", "0.00%"),
            ("Max Loss", "max_loss", "0.00%"),
            ("Avg Hold", "avg_hold", "0s"),
        ]
        
        self.stats_labels = {}
        for i, (label, key, default) in enumerate(stats_data):
            row = i // 2
            col = (i % 2) * 2
            
            label_widget = QLabel(label + ":")
            label_widget.setStyleSheet("color: #8899aa; font-size: 12px;")
            stats_layout.addWidget(label_widget, row, col)
            
            self.stats_labels[key] = QLabel(default)
            self.stats_labels[key].setStyleSheet("color: #d8e2ef; font-size: 14px; font-weight: bold;")
            stats_layout.addWidget(self.stats_labels[key], row, col + 1)
        
        stats_layout.setColumnStretch(4, 1)
        
        layout.addWidget(stats_group)
        layout.addStretch()
        
        return widget
    
    def _build_controls(self, layout):
        """Кнопки управления"""
        controls = QHBoxLayout()
        controls.setSpacing(8)
        
        self.start_btn = QPushButton("▶ Start")
        self.start_btn.setFixedSize(80, 34)
        self.start_btn.setStyleSheet("""
            QPushButton {
                background: #00c853;
                color: white;
                font-size: 13px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: #00e676;
            }
            QPushButton:disabled {
                background: #2a3a4a;
                color: #556677;
            }
        """)
        self.start_btn.clicked.connect(lambda: self.start_requested.emit(self.card_id))
        
        self.stop_btn = QPushButton("⏹ Stop")
        self.stop_btn.setFixedSize(80, 34)
        self.stop_btn.setStyleSheet("""
            QPushButton {
                background: #ff5252;
                color: white;
                font-size: 13px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: #ff1744;
            }
            QPushButton:disabled {
                background: #2a3a4a;
                color: #556677;
            }
        """)
        self.stop_btn.clicked.connect(lambda: self.stop_requested.emit(self.card_id))
        self.stop_btn.setEnabled(False)
        
        self.restart_btn = QPushButton("🔄 Restart")
        self.restart_btn.setFixedSize(80, 34)
        self.restart_btn.setStyleSheet("""
            QPushButton {
                background: #ffa726;
                color: white;
                font-size: 13px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: #ffb74d;
            }
            QPushButton:disabled {
                background: #2a3a4a;
                color: #556677;
            }
        """)
        self.restart_btn.clicked.connect(lambda: self.restart_requested.emit(self.card_id))
        self.restart_btn.setEnabled(False)
        
        controls.addWidget(self.start_btn)
        controls.addWidget(self.stop_btn)
        controls.addWidget(self.restart_btn)
        controls.addStretch()
        
        layout.addLayout(controls)

        # ===== HISTORY CONTROLS — отдельная строка, всегда видимая =====
        history_controls = QHBoxLayout()
        history_controls.setSpacing(8)
        history_label = QLabel("📊 ИСТОРИЯ")
        history_label.setStyleSheet("color: #9fb3c8; font-size: 12px; font-weight: bold;")
        history_controls.addWidget(history_label)

        self.history_btn = QPushButton("📚 Собрать историю")
        self.history_btn.setFixedSize(170, 36)
        self.history_btn.setToolTip("Начать/остановить запись данных спреда каждую секунду")
        self.history_btn.setStyleSheet("""
            QPushButton { background: #1565c0; color: white; border: 1px solid #42a5f5; border-radius: 5px; font-weight: bold; }
            QPushButton:hover { background: #1976d2; }
            QPushButton:pressed { background: #0d47a1; }
        """)
        self.history_btn.clicked.connect(self._toggle_history)

        self.history_view_btn = QPushButton("📈 Открыть историю")
        self.history_view_btn.setFixedSize(170, 36)
        self.history_view_btn.setToolTip("Открыть сохранённую историю и посекундный график")
        self.history_view_btn.setStyleSheet("""
            QPushButton { background: #37474f; color: white; border: 1px solid #78909c; border-radius: 5px; font-weight: bold; }
            QPushButton:hover { background: #455a64; }
        """)
        self.history_view_btn.clicked.connect(lambda: self.history_view_requested.emit(self.card_id))

        history_controls.addWidget(self.history_btn)
        history_controls.addWidget(self.history_view_btn)
        history_controls.addStretch()
        layout.addLayout(history_controls)

    def _toggle_history(self):
        collecting = not bool(getattr(self.card_data, "history_collecting", False))
        self.history_toggle_requested.emit(self.card_id, collecting)
    
    def _build_status(self, layout):
        """Строка статуса"""
        status_layout = QHBoxLayout()
        status_layout.setSpacing(10)
        
        # Иконка статуса
        self.status_icon = QLabel("⏳")
        self.status_icon.setStyleSheet("font-size: 16px;")
        self.status_icon.setFixedWidth(28)
        
        # Текст статуса
        self.status_label = QLabel("Waiting for signal...")
        self.status_label.setStyleSheet("color: #8899aa; font-size: 13px;")
        
        # Информация о карточке
        self.card_info_label = QLabel("ID: " + self.card_id[-8:])
        self.card_info_label.setStyleSheet("color: #556677; font-size: 10px;")
        
        status_layout.addWidget(self.status_icon)
        status_layout.addWidget(self.status_label)
        status_layout.addStretch()
        status_layout.addWidget(self.card_info_label)
        
        layout.addLayout(status_layout)
    
    # ==========================================================
    # 🔥 ПРЕДПРОСМОТР USDT
    # ==========================================================
    
    def _update_order_preview(self):
        """Обновляет предпросмотр суммы в USDT"""
        try:
            card = self.card_data
            price = card.long_bid or card.long_ask or card.short_bid or card.short_ask or 0
            
            if price <= 0:
                self.order_usdt_label.setText("(~$0.00)")
                self.position_total_label.setText("Позиция: ~$0.00")
                return
            
            margin_usd = float(self.order_size_edit.text() or 0)
            leverage = int(self.leverage_edit.text() or 1)
            total_position = margin_usd * leverage
            
            symbol = self.card_data.symbol.replace("USDT", "")
            self.order_symbol_label.setText("USDT")
            self.order_usdt_label.setText(f"(маржа ${margin_usd:.2f})")
            self.position_total_label.setText(f"Позиция: ~${total_position:.2f}")
            
        except ValueError:
            self.order_usdt_label.setText("(~$0.00)")
            self.position_total_label.setText("Позиция: ~$0.00")
    
    # ==========================================================
    # ЗАГРУЗКА И СОХРАНЕНИЕ НАСТРОЕК
    # ==========================================================
    
    def _load_settings(self):
        """Загрузка настроек в UI"""
        s = self.card_data.settings
        
        # Основные
        self.side_combo.setCurrentText(self.card_data.side.value if hasattr(self.card_data, 'side') else "Auto")
        self.open_spread_edit.setText(str(s.open_spread))
        self.close_spread_edit.setText(str(s.close_spread))
        
        # 🔥 НОВЫЕ ПОЛЯ
        self.order_size_edit.setText(str(getattr(s, "trade_margin_usd", 1.0)))
        self.leverage_edit.setText(str(s.leverage))
        self.max_orders_edit.setText(str(s.max_orders))
        
        # Подтверждения
        self.open_confirm_edit.setText(str(s.open_confirm_ticks))
        self.close_confirm_edit.setText(str(s.close_confirm_ticks))
        self.open_delay_edit.setText("0")
        self.close_delay_edit.setText("0")
        
        # Защита
        self.trailing_edit.setText(str(s.trailing_drawdown))
        self.stop_loss_edit.setText(str(s.stop_loss))
        self.max_hold_edit.setText(str(s.max_hold_seconds))
        self.cooldown_edit.setText(str(s.cooldown_seconds))
        
        # Обновляем предпросмотр
        self._update_order_preview()
    
    def _save_settings(self):
        """Сохранение настроек"""
        try:
            # Получаем значения из полей
            settings = {
                'open_spread': float(self.open_spread_edit.text()),
                'close_spread': float(self.close_spread_edit.text()),
                'open_confirm_ticks': int(self.open_confirm_edit.text()),
                'close_confirm_ticks': int(self.close_confirm_edit.text()),
                'trailing_drawdown': float(self.trailing_edit.text()),
                'stop_loss': float(self.stop_loss_edit.text()),
                'cooldown_seconds': int(self.cooldown_edit.text()),
                'max_hold_seconds': int(self.max_hold_edit.text()),
                'trade_margin_usd': float(self.order_size_edit.text()),
                'leverage': int(self.leverage_edit.text()),
                'max_orders': int(self.max_orders_edit.text()),
            }
            
            # Обновляем side
            side_text = self.side_combo.currentText()
            if side_text == "Auto":
                self.card_data.side = CardSide.AUTO
            elif side_text == "Long":
                self.card_data.side = CardSide.LONG
            elif side_text == "Short":
                self.card_data.side = CardSide.SHORT
            
            # Отправляем сигнал
            self.settings_changed.emit(self.card_id, settings)
            
            # Обновляем локальные данные
            for key, value in settings.items():
                if hasattr(self.card_data.settings, key):
                    setattr(self.card_data.settings, key, value)
            
            # Показываем уведомление
            self.status_label.setText("✅ Settings saved!")
            self.status_label.setStyleSheet("color: #00c853; font-size: 13px;")
            
            # Сбрасываем через 2 секунды
            QTimer.singleShot(2000, self._reset_status_label)
            
            print(f"💾 Settings saved for {self.card_id}")
            
        except ValueError as e:
            print(f"❌ Invalid settings: {e}")
            self.status_label.setText("❌ Invalid values!")
            self.status_label.setStyleSheet("color: #ff5252; font-size: 13px;")
    
    def _reset_status_label(self):
        """Сброс текста статуса"""
        self.status_label.setText("Waiting for signal...")
        self.status_label.setStyleSheet("color: #8899aa; font-size: 13px;")
    
    # ==========================================================
    # ОБНОВЛЕНИЕ ОТОБРАЖЕНИЯ
    # ==========================================================
    
    def _update_funding_tick(self):
        """Update only Funding labels/countdown; do not repaint the card."""
        try:
            self._update_funding(self.card_data)
        except Exception:
            pass

    def update_view(self):
        """Обновление всех данных на карточке"""
        card = self.card_data
        
        # 1. Статус
        self._update_status(card)
        
        # 2. Спред
        self._update_spread(card)
        
        # 3. Цены
        self._update_prices(card)
        self._update_funding(card)
        
        # 4. Позиция
        self._update_position(card)
        
        # 5. Статистика
        self._update_stats(card)
        
        # 6. Кнопки
        self._update_buttons(card)
        
        # 7. График (реальное время)
        self._update_chart(card)
        
        # 8. Обновляем предпросмотр USDT
        self._update_order_preview()
    
    # ==========================================================
    # ОБНОВЛЕНИЕ ГРАФИКА
    # ==========================================================
    
    def _update_chart(self, card: CardData):
        """Обновление графика спреда в реальном времени"""
        
        if not hasattr(self, "spread_chart"):
            return

        # 1. РЕЖИМ
        side = getattr(card, "side", None)

        if side is not None:
            if hasattr(side, "value"):
                side_value = str(side.value).upper()
            else:
                side_value = str(side).upper()

            if side_value in ("LONG", "SHORT", "AUTO"):
                self.spread_chart.set_mode(side_value)

        # 2. НАСТРОЙКИ КАРТОЧКИ
        settings = getattr(card, "settings", None)

        if settings is not None:
            self.spread_chart.set_settings(
                open_spread=getattr(settings, "open_spread", 0.0),
                close_spread=getattr(settings, "close_spread", 0.0),
                stop_loss=getattr(settings, "stop_loss", 0.0),
                side=side_value if side is not None else None
            )

        # 3. ТЕКУЩИЙ СПРЕД
        current_spread = float(
            getattr(card, "current_spread_percent", 0.0) or 0.0
        )

        self.spread_chart.add_point(current_spread)

        # 4. ENTRY
        position = getattr(card, "position", None)

        if position is not None:
            entry_spread = float(
                getattr(position, "entry_spread", 0.0) or 0.0
            )

            if entry_spread != 0.0:
                self.spread_chart.set_entry(entry_spread)

            # 5. EXIT
            close_spread = float(
                getattr(position, "close_spread", 0.0) or 0.0
            )

            if close_spread != 0.0:
                self.spread_chart.set_exit(close_spread)

            # 6. PNL
            if hasattr(self.spread_chart, "set_position_pnl"):
                self.spread_chart.set_position_pnl(
                    getattr(position, "profit", 0.0) or 0.0
                )
    
    def _update_status(self, card: CardData):
        """Обновление статуса"""
        status = card.status
        
        status_icons = {
            CardStatus.WAITING: "⏳",
            CardStatus.CONFIRM: "🔄",
            CardStatus.OPENING: "📤",
            CardStatus.OPENED: "🟢",
            CardStatus.TRAILING: "📈",
            CardStatus.CLOSING: "🔴",
            CardStatus.COOLDOWN: "⏰",
            CardStatus.STOPPED: "⛔",
        }
        
        status_colors = {
            CardStatus.WAITING: "#8899aa",
            CardStatus.CONFIRM: "#ffa726",
            CardStatus.OPENING: "#42a5f5",
            CardStatus.OPENED: "#00c853",
            CardStatus.TRAILING: "#ffa726",
            CardStatus.CLOSING: "#ff5252",
            CardStatus.COOLDOWN: "#42a5f5",
            CardStatus.STOPPED: "#ff5252",
        }
        
        status_texts = {
            CardStatus.WAITING: "Waiting",
            CardStatus.CONFIRM: "Confirming",
            CardStatus.OPENING: "Opening",
            CardStatus.OPENED: "Opened",
            CardStatus.TRAILING: "Trailing",
            CardStatus.CLOSING: "Closing",
            CardStatus.COOLDOWN: "Cooldown",
            CardStatus.STOPPED: "Stopped",
        }
        
        icon = status_icons.get(status, "⏳")
        color = status_colors.get(status, "#8899aa")
        text = status_texts.get(status, status.value)
        
        self.status_icon.setText(icon)
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 18px;")
        self.status_text.setText(text)
        self.status_text.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: bold;")
    
    def _update_spread(self, card: CardData):
        """Обновление спреда"""
        spread = card.current_spread_percent
        spread_abs = card.short_bid - card.long_ask
        
        if spread > 0.3:
            color = "#00c853"
        elif spread > 0:
            color = "#8bc34a"
        elif spread > -0.3:
            color = "#ffa726"
        else:
            color = "#ff5252"
        
        self.spread_value.setText(f"{spread:.4f}%")
        self.spread_value.setStyleSheet(f"font-size: 24px; font-weight: bold; color: {color};")
        self.spread_abs.setText(f"({spread_abs:.6f})")
    
    def _update_prices(self, card: CardData):
        """Показывает реальные LONG/SHORT ноги; Auto меняет их местами по знаку."""
        if getattr(card, "side", CardSide.AUTO) == CardSide.AUTO and card.current_spread_percent < 0:
            long_name, long_bid, long_ask = card.short_exchange, card.short_bid, card.short_ask
            short_name, short_bid, short_ask = card.long_exchange, card.long_bid, card.long_ask
        else:
            long_name, long_bid, long_ask = card.long_exchange, card.long_bid, card.long_ask
            short_name, short_bid, short_ask = card.short_exchange, card.short_bid, card.short_ask

        self.long_name_label.setText(long_name)
        self.short_name_label.setText(short_name)
        self.long_bid_label.setText(f"{long_bid:.6f}")
        self.long_ask_label.setText(f"{long_ask:.6f}")
        self.short_bid_label.setText(f"{short_bid:.6f}")
        self.short_ask_label.setText(f"{short_ask:.6f}")
    
    def _update_funding(self, card: CardData):
        """Show funding sign/rate, interval (1/2/4/8h) and live countdown."""
        import time

        def render(rate, period, next_time, rate_label, period_label, next_label):
            rate = float(rate or 0.0)
            sign = "+" if rate > 0 else ""
            rate_label.setText(f"{sign}{rate * 100:.4f}%")
            rate_label.setStyleSheet(
                f"color: {'#00c853' if rate > 0 else '#ff5252' if rate < 0 else '#d8e2ef'}; "
                "font-family: monospace; font-size: 12px; font-weight: bold;"
            )
            period_label.setText(f"{int(period)}h" if period else "--")

            if next_time:
                remaining = max(0, int(float(next_time) - time.time()))
                h, rem = divmod(remaining, 3600)
                m, sec = divmod(rem, 60)
                next_label.setText(f"{h:02d}:{m:02d}:{sec:02d}")
                next_label.setStyleSheet(
                    "color: #ffa726; font-family: monospace; font-size: 12px; font-weight: bold;"
                    if remaining <= 600 else
                    "color: #8899aa; font-family: monospace; font-size: 12px;"
                )
            else:
                next_label.setText("--:--:--")

        render(card.long_funding_rate, card.long_funding_period, card.long_funding_next_time,
               self.long_funding_label, self.long_funding_period_label, self.long_funding_next_label)
        render(card.short_funding_rate, card.short_funding_period, card.short_funding_next_time,
               self.short_funding_label, self.short_funding_period_label, self.short_funding_next_label)

    def _update_position(self, card: CardData):
        """Обновление информации о позиции"""
        pos = card.position
        
        if pos.entry_spread != 0:
            self.entry_label.setText(f"{pos.entry_spread:.4f}%")
            self.entry_label.setStyleSheet("color: #d8e2ef; font-size: 13px; font-weight: bold;")
        else:
            self.entry_label.setText("--")
            self.entry_label.setStyleSheet("color: #8899aa; font-size: 13px;")
        
        pnl = pos.profit
        if pnl != 0:
            pnl_color = "#00c853" if pnl > 0 else "#ff5252"
            self.pnl_label.setText(f"{pnl:.4f}%")
            self.pnl_label.setStyleSheet(f"color: {pnl_color}; font-size: 13px; font-weight: bold;")
        else:
            self.pnl_label.setText("0.00%")
            self.pnl_label.setStyleSheet("color: #8899aa; font-size: 13px;")
        
        if pos.open_time:
            elapsed = (datetime.now() - pos.open_time).total_seconds()
            hours = int(elapsed // 3600)
            minutes = int((elapsed % 3600) // 60)
            seconds = int(elapsed % 60)
            self.time_label.setText(f"{hours:02d}:{minutes:02d}:{seconds:02d}")
        else:
            self.time_label.setText("--:--:--")
        
        # Показываем маржу и фактический номинал позиции
        margin_usd = float(getattr(card.settings, 'trade_margin_usd', 1.0))
        leverage = int(card.settings.leverage)
        position_usd = margin_usd * leverage
        self.size_label.setText(f"${margin_usd:.2f} margin / ${position_usd:.2f} position ({leverage}x)")
    
    def _update_stats(self, card: CardData):
        """Обновление статистики"""
        self.stats_labels['trades'].setText(str(card.total_trades))
        self.stats_labels['winning'].setText(str(card.winning_trades))
        self.stats_labels['losing'].setText(str(card.losing_trades))
        self.stats_labels['winrate'].setText(f"{card.get_win_rate():.1f}%")
        
        profit = card.total_profit
        profit_color = "#00c853" if profit > 0 else "#ff5252" if profit < 0 else "#d8e2ef"
        self.stats_labels['total_pnl'].setText(f"{profit:.4f}%")
        self.stats_labels['total_pnl'].setStyleSheet(f"color: {profit_color}; font-size: 14px; font-weight: bold;")
        
        self.stats_labels['max_profit'].setText(f"{card.position.profit:.4f}%" if card.position.profit > 0 else "0.00%")
        self.stats_labels['max_loss'].setText(f"{card.position.profit:.4f}%" if card.position.profit < 0 else "0.00%")
        self.stats_labels['avg_hold'].setText("0s")
    
    def _update_buttons(self, card: CardData):
        """Обновление состояния кнопок"""
        is_active = card.is_active
        is_open = card.status == CardStatus.OPENED
        
        self.start_btn.setEnabled(not is_active and not is_open)
        self.stop_btn.setEnabled(is_active or is_open)
        self.restart_btn.setEnabled(True)
        self.history_btn.setText("⏹ Остановить историю" if getattr(card, "history_collecting", False) else "📚 Собрать историю")
        self.history_view_btn.setEnabled(True)
        
        if is_open:
            self.start_btn.setEnabled(False)
            self.stop_btn.setEnabled(True)
        elif is_active:
            self.start_btn.setEnabled(False)
            self.stop_btn.setEnabled(True)
        else:
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
    
    # ==========================================================
    # ОБНОВЛЕНИЕ ДАННЫХ
    # ==========================================================
    
    def update_data(self, card_data: CardData):
        """Обновление данных карточки"""
        self.card_data = card_data
        self.update_view()
    
    # ==========================================================
    # ЗАКРЫТИЕ КАРТОЧКИ
    # ==========================================================
    
    def closeEvent(self, event):
        """Закрытие карточки"""
        if self._is_closing:
            event.accept()
            return
        
        self._is_closing = True
        print(f"🗑️ Closing card {self.card_id}")
        
        if hasattr(self, 'update_timer'):
            self.update_timer.stop()
        
        if hasattr(self, 'spread_chart'):
            self.spread_chart.clear()
            self.spread_chart.deleteLater()
        
        super().closeEvent(event)
        event.accept()