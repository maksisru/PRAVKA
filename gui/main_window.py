# gui/main_window.py

import asyncio
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QScrollArea, QComboBox,
    QLineEdit, QDialog, QDialogButtonBox,
    QGridLayout, QGroupBox, QMessageBox
)

from core.terminal import ArbitrageTerminal
from gui.cards.arbitrage_card import ArbitrageCard
from models.card_data import CardSettings, CardSide
from gui.history_dialog import HistoryDialog
from gui.pair_finder_dialog import PairFinderDialog


class MainWindow(QMainWindow):
    """Главное окно приложения"""
    
    def __init__(
        self,
        bybit_api_key: str = "",
        bybit_api_secret: str = "",
        bybit_testnet: bool = True,
        mexc_api_key: str = "",
        mexc_api_secret: str = "",
        binance_api_key: str = "",
        binance_api_secret: str = "",
        binance_testnet: bool = False,
        bingx_api_key: str = "",
        bingx_api_secret: str = "",
        bingx_testnet: bool = False,
    ):
        super().__init__()
        
        self.setWindowTitle("🚀 Arbitrage Terminal")
        self.setGeometry(100, 100, 1400, 900)
        self.setStyleSheet("""
            QMainWindow {
                background: #0a1520;
            }
            QLabel {
                color: #d8e2ef;
            }
        """)
        
        self.terminal = ArbitrageTerminal(
            bybit_api_key=bybit_api_key,
            bybit_api_secret=bybit_api_secret,
            bybit_testnet=bybit_testnet,
            mexc_api_key=mexc_api_key,
            mexc_api_secret=mexc_api_secret,
            binance_api_key=binance_api_key,
            binance_api_secret=binance_api_secret,
            binance_testnet=binance_testnet,
            bingx_api_key=bingx_api_key,
            bingx_api_secret=bingx_api_secret,
            bingx_testnet=bingx_testnet,
        )
        
        self.terminal.card_created.connect(self._on_card_created)
        self.terminal.card_updated.connect(self._on_card_updated)
        self.terminal.card_removed.connect(self._on_card_removed)
        
        self.card_widgets = {}
        self._ready = False
        
        self._setup_ui()
        self._set_buttons_enabled(False)
        
        # Coalesce high-frequency WebSocket card updates.
        # One GUI flush per 50ms is enough; latest CardData wins.
        self._pending_card_updates = {}
        self._card_update_timer = QTimer(self)
        self._card_update_timer.setSingleShot(True)
        self._card_update_timer.timeout.connect(self._flush_card_updates)

        self.stats_timer = QTimer()
        self.stats_timer.timeout.connect(self._update_stats)
        self.stats_timer.start(2000)
    
    def set_ready(self, ready: bool):
        self._ready = ready
        if ready:
            self._set_buttons_enabled(True)
    
    def _set_buttons_enabled(self, enabled: bool):
        self.add_btn.setEnabled(enabled)
        self.pair_finder_btn.setEnabled(enabled)
        self.balance_btn.setEnabled(enabled)
        self.clear_btn.setEnabled(enabled)
    
    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        
        main_layout = QVBoxLayout(central)
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        top_panel = self._build_top_panel()
        main_layout.addLayout(top_panel)
        
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("""
            QScrollArea {
                border: none;
                background: #0a1520;
            }
            QScrollBar:vertical {
                background: #1a2a3a;
                width: 10px;
                border-radius: 5px;
            }
            QScrollBar::handle:vertical {
                background: #3a5a7a;
                border-radius: 5px;
                min-height: 30px;
            }
            QScrollBar::handle:vertical:hover {
                background: #4a6a8a;
            }
            QScrollBar:horizontal {
                background: #1a2a3a;
                height: 10px;
                border-radius: 5px;
            }
            QScrollBar::handle:horizontal {
                background: #3a5a7a;
                border-radius: 5px;
                min-width: 30px;
            }
            QScrollBar::handle:horizontal:hover {
                background: #4a6a8a;
            }
        """)
        
        self.cards_container = QWidget()
        self.cards_layout = QHBoxLayout(self.cards_container)
        self.cards_layout.setSpacing(10)
        self.cards_layout.setContentsMargins(10, 10, 10, 10)
        self.cards_layout.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        
        scroll.setWidget(self.cards_container)
        main_layout.addWidget(scroll)
        
        bottom_panel = self._build_bottom_panel()
        main_layout.addLayout(bottom_panel)
    
    def _build_top_panel(self):
        layout = QHBoxLayout()
        layout.setSpacing(10)
        
        self.add_btn = QPushButton("➕ Create Card")
        self.add_btn.setStyleSheet("""
            QPushButton {
                background: #2a4a6a;
                color: white;
                padding: 10px 20px;
                border: none;
                border-radius: 6px;
                font-weight: bold;
                font-size: 13px;
            }
            QPushButton:hover {
                background: #3a6a8a;
            }
            QPushButton:disabled {
                background: #1a2a3a;
                color: #556677;
            }
        """)
        self.add_btn.clicked.connect(self._show_create_dialog)
        layout.addWidget(self.add_btn)

        self.pair_finder_btn = QPushButton("🔎 Подбор пар")
        self.pair_finder_btn.setStyleSheet("""
            QPushButton {
                background: #1d3854;
                color: white;
                padding: 10px 16px;
                border: 1px solid #2d5478;
                border-radius: 6px;
                font-weight: bold;
                font-size: 13px;
            }
            QPushButton:hover { background: #28506f; }
            QPushButton:disabled { background: #1a2a3a; color: #556677; }
        """)
        self.pair_finder_btn.clicked.connect(self._show_pair_finder)
        layout.addWidget(self.pair_finder_btn)
        
        self.cards_count = QLabel("📊 Cards: 0")
        self.cards_count.setStyleSheet("color: #d8e2ef; font-size: 14px; font-weight: bold;")
        layout.addWidget(self.cards_count)
        
        self.active_count = QLabel("🟢 Active: 0")
        self.active_count.setStyleSheet("color: #00c853; font-size: 14px; font-weight: bold;")
        layout.addWidget(self.active_count)
        
        self.balance_btn = QPushButton("💰 Balance")
        self.balance_btn.setStyleSheet("""
            QPushButton {
                background: #2a4a2a;
                color: white;
                padding: 8px 16px;
                border: none;
                border-radius: 6px;
                font-weight: bold;
                font-size: 12px;
            }
            QPushButton:hover {
                background: #3a6a3a;
            }
            QPushButton:disabled {
                background: #1a2a3a;
                color: #556677;
            }
        """)
        self.balance_btn.clicked.connect(self._show_balance)
        layout.addWidget(self.balance_btn)
        
        self.clear_btn = QPushButton("🗑️ Clear All")
        self.clear_btn.setStyleSheet("""
            QPushButton {
                background: #6a2a2a;
                color: white;
                padding: 8px 16px;
                border: none;
                border-radius: 6px;
                font-weight: bold;
                font-size: 12px;
            }
            QPushButton:hover {
                background: #8a3a3a;
            }
            QPushButton:disabled {
                background: #1a2a3a;
                color: #556677;
            }
        """)
        self.clear_btn.clicked.connect(self._clear_all_cards)
        layout.addWidget(self.clear_btn)
        
        layout.addStretch()
        
        version_label = QLabel("v1.0.0")
        version_label.setStyleSheet("color: #556677; font-size: 11px;")
        layout.addWidget(version_label)
        
        return layout
    
    def _build_bottom_panel(self):
        layout = QHBoxLayout()
        layout.setSpacing(15)
        
        self.stats_labels = {}
        stats = [
            ("📈 Total Trades", "trades"),
            ("🎯 Win Rate", "winrate"),
            ("💰 Total PnL", "pnl"),
            ("🟢 Active Cards", "active_cards"),
        ]
        
        for label, key in stats:
            group = QGroupBox(label)
            group.setStyleSheet("""
                QGroupBox {
                    color: #8899aa;
                    border: 1px solid #1a2a3a;
                    border-radius: 6px;
                    padding: 4px 10px;
                    font-size: 11px;
                }
                QGroupBox::title {
                    subcontrol-origin: margin;
                    left: 8px;
                    padding: 0 6px;
                }
            """)
            self.stats_labels[key] = QLabel("0")
            self.stats_labels[key].setStyleSheet("color: #d8e2ef; font-size: 16px; font-weight: bold;")
            self.stats_labels[key].setAlignment(Qt.AlignCenter)
            
            g_layout = QVBoxLayout(group)
            g_layout.addWidget(self.stats_labels[key])
            g_layout.setContentsMargins(4, 2, 4, 2)
            
            layout.addWidget(group)
        
        layout.addStretch()
        
        return layout
    
    def _show_create_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Create New Card")
        dialog.setMinimumWidth(420)
        dialog.setStyleSheet("""
            QDialog {
                background: #0d1a2b;
            }
            QLabel {
                color: #d8e2ef;
                font-size: 12px;
            }
            QLineEdit, QComboBox {
                background: #1a2a3a;
                color: #d8e2ef;
                border: 1px solid #26384c;
                border-radius: 4px;
                padding: 6px 8px;
                font-size: 12px;
            }
            QLineEdit:focus, QComboBox:focus {
                border-color: #3a6a8a;
            }
        """)
        
        layout = QGridLayout(dialog)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 20, 20, 20)
        
        row = 0
        layout.addWidget(QLabel("Symbol:"), row, 0)
        symbol_input = QLineEdit("BTCUSDT")
        symbol_input.setPlaceholderText("e.g. BTCUSDT")
        layout.addWidget(symbol_input, row, 1)
        
        row += 1
        layout.addWidget(QLabel("Long Exchange:"), row, 0)
        long_combo = QComboBox()
        long_combo.addItems(["bybit", "mexc", "binance", "bingx"])
        layout.addWidget(long_combo, row, 1)
        
        row += 1
        layout.addWidget(QLabel("Short Exchange:"), row, 0)
        short_combo = QComboBox()
        short_combo.addItems(["mexc", "bybit", "binance", "bingx"])
        layout.addWidget(short_combo, row, 1)
        
        row += 1
        layout.addWidget(QLabel("Side:"), row, 0)
        side_combo = QComboBox()
        side_combo.addItems(["Auto", "Long", "Short"])
        layout.addWidget(side_combo, row, 1)
        
        row += 1
        layout.addWidget(QLabel("Margin / Leg ($):"), row, 0)
        size_input = QLineEdit("1.00")
        size_input.setPlaceholderText("e.g. 1.00")
        layout.addWidget(size_input, row, 1)
        
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.setStyleSheet("""
            QPushButton {
                background: #2a4a6a;
                color: white;
                padding: 8px 20px;
                border: none;
                border-radius: 4px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: #3a6a8a;
            }
            QPushButton:last-child {
                background: #6a2a2a;
            }
            QPushButton:last-child:hover {
                background: #8a3a3a;
            }
        """)
        layout.addWidget(buttons, row + 1, 0, 1, 2)
        
        if dialog.exec() == QDialog.Accepted:
            symbol = symbol_input.text().upper().strip()
            long_exchange = long_combo.currentText()
            short_exchange = short_combo.currentText()
            side = side_combo.currentText()
            size = float(size_input.text())
            
            if not symbol:
                QMessageBox.warning(self, "Error", "Please enter a symbol")
                return
            
            settings = CardSettings()
            settings.trade_margin_usd = size
            
            side_value = side
            
            try:
                card = self.terminal.create_card(
                    symbol=symbol,
                    long_exchange=long_exchange,
                    short_exchange=short_exchange,
                    side=side_value,
                    settings=settings
                )
                print(f"✅ Card created: {card.card_id}")
            except Exception as e:
                print(f"❌ Error creating card: {e}")
                QMessageBox.warning(self, "Error", f"Failed to create card: {e}")
    
    def _show_pair_finder(self):
        dlg = PairFinderDialog(self.terminal, self)
        dlg.exec()

    def _show_balance(self):
        try:
            future = self.terminal._run_async(self.terminal.get_balance())
            try:
                balances = future.result(timeout=10)
                self._show_balance_dialog(balances)
            except asyncio.TimeoutError:
                QMessageBox.warning(self, "Error", "Timeout fetching balance")
            except Exception as e:
                QMessageBox.warning(self, "Error", f"Error fetching balance: {e}")
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Error: {e}")
    
    def _show_balance_dialog(self, balances):
        dialog = QDialog(self)
        dialog.setWindowTitle("💰 Balances")
        dialog.setMinimumWidth(400)
        dialog.setStyleSheet("""
            QDialog {
                background: #0d1a2b;
            }
            QLabel {
                color: #d8e2ef;
                font-size: 12px;
            }
        """)
        
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)
        
        for exchange, data in balances.items():
            group = QGroupBox(exchange.upper())
            group.setStyleSheet("""
                QGroupBox {
                    color: #d8e2ef;
                    border: 1px solid #1a2a3a;
                    border-radius: 6px;
                    margin-top: 8px;
                }
                QGroupBox::title {
                    subcontrol-origin: margin;
                    left: 10px;
                    padding: 0 5px;
                }
            """)
            g_layout = QVBoxLayout(group)
            g_layout.setContentsMargins(10, 8, 10, 8)
            
            if isinstance(data, dict) and 'error' not in data:
                balance_found = False
                
                if 'result' in data:
                    result = data['result']
                    if 'list' in result and result['list']:
                        for item in result['list']:
                            if 'coin' in item and 'walletBalance' in item:
                                g_layout.addWidget(QLabel(
                                    f"{item['coin']}: {float(item['walletBalance']):.6f}"
                                ))
                                balance_found = True
                    elif 'totalEquity' in result:
                        g_layout.addWidget(QLabel(
                            f"Total Equity: {float(result['totalEquity']):.6f}"
                        ))
                        balance_found = True
                elif 'data' in data:
                    for item in data['data']:
                        g_layout.addWidget(QLabel(
                            f"{item.get('asset', 'USDT')}: {float(item.get('free', 0)):.6f}"
                        ))
                        balance_found = True
                else:
                    g_layout.addWidget(QLabel(str(data)))
                    balance_found = True
                
                if not balance_found:
                    g_layout.addWidget(QLabel("No balance data available"))
            else:
                g_layout.addWidget(QLabel(f"❌ Error: {data.get('error', 'Unknown error')}"))
            
            layout.addWidget(group)
        
        close_btn = QPushButton("Close")
        close_btn.setStyleSheet("""
            QPushButton {
                background: #2a4a6a;
                color: white;
                padding: 8px 20px;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                min-width: 80px;
            }
            QPushButton:hover {
                background: #3a6a8a;
            }
        """)
        close_btn.clicked.connect(dialog.accept)
        
        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(close_btn)
        button_layout.addStretch()
        layout.addLayout(button_layout)
        
        dialog.exec()
    
    def _clear_all_cards(self):
        reply = QMessageBox.question(
            self,
            "Clear All Cards",
            "Are you sure you want to remove all cards?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            for card_id in list(self.card_widgets.keys()):
                self.terminal.remove_card(card_id)
            print("🗑️ All cards cleared")
    
    def _on_card_created(self, card_data):
        widget = ArbitrageCard(card_data)
        
        widget.remove_requested.connect(self._on_card_remove)
        widget.start_requested.connect(self._on_card_start)
        widget.stop_requested.connect(self._on_card_stop)
        widget.restart_requested.connect(self._on_card_restart)
        widget.settings_changed.connect(self._on_card_settings_changed)
        widget.history_toggle_requested.connect(self._on_history_toggle)
        widget.history_view_requested.connect(self._on_history_view)
        
        self.card_widgets[card_data.card_id] = widget
        self.cards_layout.addWidget(widget)
        
        self._update_counts()
    
    def _on_history_toggle(self, card_id, enabled):
        if enabled:
            self.terminal.start_history(card_id)
        else:
            self.terminal.stop_history(card_id)

    def _on_history_view(self, card_id):
        card = self.terminal.get_card(card_id)
        if not card:
            return
        points = self.terminal.get_history_points(card_id)
        dlg = HistoryDialog(card, points, self)
        dlg.exec()

    def _on_card_updated(self, card_data):
        # WebSocket feeds can generate many updates per second. Keep only the
        # newest state for each card and repaint the GUI in batches.
        self._pending_card_updates[card_data.card_id] = card_data
        if not self._card_update_timer.isActive():
            self._card_update_timer.start(50)

    def _flush_card_updates(self):
        pending = self._pending_card_updates
        self._pending_card_updates = {}

        for card_id, card_data in pending.items():
            widget = self.card_widgets.get(card_id)
            if widget is not None:
                widget.update_data(card_data)
    
    def _on_card_removed(self, card_id):
        if card_id in self.card_widgets:
            widget = self.card_widgets[card_id]
            self.cards_layout.removeWidget(widget)
            widget.deleteLater()
            del self.card_widgets[card_id]
            self._update_counts()
    
    def _on_card_remove(self, card_id):
        reply = QMessageBox.question(
            self,
            "Remove Card",
            f"Are you sure you want to remove card {card_id}?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            self.terminal.remove_card(card_id)
    
    def _on_card_start(self, card_id):
        self.terminal.start_card(card_id)
    
    def _on_card_stop(self, card_id):
        self.terminal.stop_card(card_id)
    
    def _on_card_restart(self, card_id):
        self.terminal.restart_card(card_id)
    
    def _on_card_settings_changed(self, card_id, settings):
        self.terminal.update_card_settings(card_id, **settings)
    
    def _update_counts(self):
        total = len(self.card_widgets)
        active = len([c for c in self.terminal.get_all_cards() if c.is_active])
        
        self.cards_count.setText(f"📊 Cards: {total}")
        self.active_count.setText(f"🟢 Active: {active}")
    
    def _update_stats(self):
        stats = self.terminal.get_statistics()
        
        self.stats_labels['trades'].setText(str(stats['total_trades']))
        self.stats_labels['winrate'].setText(f"{stats['win_rate']:.1f}%")
        
        pnl = stats['total_profit']
        pnl_color = "#00c853" if pnl > 0 else "#ff5252" if pnl < 0 else "#d8e2ef"
        self.stats_labels['pnl'].setText(f"{pnl:.4f}%")
        self.stats_labels['pnl'].setStyleSheet(f"color: {pnl_color}; font-size: 16px; font-weight: bold;")
        
        self.stats_labels['active_cards'].setText(str(stats['active_cards']))
    
    def closeEvent(self, event):
        reply = QMessageBox.question(
            self,
            "Exit",
            "Are you sure you want to exit?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            
            try:
                future = self.terminal._run_async(self.terminal.stop())
                try:
                    future.result(timeout=5)
                except Exception:
                    pass
                event.accept()
            except Exception:
                event.accept()
        else:
            event.ignore()