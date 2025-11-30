#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
import math
import struct

import numpy as np

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QHBoxLayout, QLabel, QComboBox,
    QPushButton, QDialog, QDialogButtonBox, QMessageBox, QSlider,
    QProgressBar, QTextEdit, QTableWidget, QTableWidgetItem
)
from PyQt5.QtCore import Qt, QByteArray, QBuffer, QTimer
from PyQt5.QtGui import QPainter, QColor
from PyQt5.QtMultimedia import (
    QAudioDeviceInfo, QAudio, QAudioFormat,
    QAudioInput, QAudioOutput
)

# ----------------------------------------------------------------------
# Spektrometer-Widget
# ----------------------------------------------------------------------
class SpectrumWidget(QWidget):
    """
    Einfaches Balken-Spektrometer.
    optional:
      color = Standardfarbe
      highlight_freqs = Liste von (freq, toleranz, QColor) für besondere Töne
    """
    def __init__(self, color=QColor(0, 255, 0), highlight_freqs=None, parent=None):
        super().__init__(parent)
        self._bars = []
        self._freqs = None
        self._color = color
        self._highlight_freqs = highlight_freqs or []
        self.setMinimumHeight(120)

    def set_spectrum(self, magnitudes, freqs=None):
        """
        magnitudes: normalisierte Werte 0..1
        freqs: gleiche Länge wie magnitudes, Frequenzmitten der Balken in Hz (optional)
        """
        magnitudes = list(magnitudes)
        if not magnitudes:
            self._bars = []
            self._freqs = None
        else:
            self._bars = [max(0.0, min(1.0, m)) for m in magnitudes]
            self._freqs = list(freqs) if freqs is not None else None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0))

        if not self._bars:
            return

        w = self.width()
        h = self.height()
        n = len(self._bars)
        bar_width = max(1, w / n)

        painter.setPen(Qt.NoPen)

        for i, val in enumerate(self._bars):
            bh = val * h
            x = int(i * bar_width)
            y = int(h - bh)

            bar_color = self._color

            # Highlights für bestimmte Frequenzen
            if self._highlight_freqs and self._freqs is not None:
                f_center = self._freqs[i]
                for (target_f, tol, hi_color) in self._highlight_freqs:
                    if abs(f_center - target_f) <= tol:
                        bar_color = hi_color
                        break

            painter.setBrush(bar_color)
            painter.drawRect(x, y, int(bar_width * 0.8), int(bh))


# ----------------------------------------------------------------------
# Konfigurations-Dialog für Zeichen→Frequenz-Mapping
# ----------------------------------------------------------------------
class FreqMappingDialog(QDialog):
    def __init__(self, mapping: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Frequenz-Mapping konfigurieren")

        self._mapping = dict(sorted(mapping.items(), key=lambda kv: kv[0]))

        layout = QVBoxLayout(self)

        info = QLabel("Zeichen–Frequenz Mapping (Hz). Frequenzen sind Gleitkommazahlen.")
        layout.addWidget(info)

        self.table = QTableWidget(len(self._mapping), 2, self)
        self.table.setHorizontalHeaderLabels(["Zeichen", "Frequenz [Hz]"])
        self.table.verticalHeader().setVisible(False)

        for row, (ch, freq) in enumerate(self._mapping.items()):
            item_ch = QTableWidgetItem(ch)
            item_ch.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)  # Zeichen nicht editierbar
            self.table.setItem(row, 0, item_ch)

            item_freq = QTableWidgetItem(f"{freq:.1f}")
            self.table.setItem(row, 1, item_freq)

        self.table.resizeColumnsToContents()
        layout.addWidget(self.table)

        btns_layout = QHBoxLayout()
        self.reset_btn = QPushButton("Reset auf Standard")
        btns_layout.addWidget(self.reset_btn)
        btns_layout.addStretch()
        layout.addLayout(btns_layout)

        self.reset_btn.clicked.connect(self._reset_defaults)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _reset_defaults(self):
        # Standard-Mapping wiederherstellen
        default = AudioDeviceSelector.default_char_freq_map()
        self._mapping = dict(sorted(default.items(), key=lambda kv: kv[0]))
        self.table.setRowCount(len(self._mapping))
        for row, (ch, freq) in enumerate(self._mapping.items()):
            item_ch = QTableWidgetItem(ch)
            item_ch.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
            self.table.setItem(row, 0, item_ch)
            item_freq = QTableWidgetItem(f"{freq:.1f}")
            self.table.setItem(row, 1, item_freq)
        self.table.resizeColumnsToContents()

    def mapping(self) -> dict:
        """Aktuelles Mapping aus der Tabelle lesen."""
        result = {}
        for row in range(self.table.rowCount()):
            item_ch = self.table.item(row, 0)
            item_freq = self.table.item(row, 1)
            if item_ch is None or item_freq is None:
                continue
            ch = item_ch.text()
            try:
                freq = float(item_freq.text())
            except ValueError:
                continue
            result[ch] = freq
        return result


# ----------------------------------------------------------------------
# Einstellungs-Dialog (Input/Output)
# ----------------------------------------------------------------------
class DeviceSettingsDialog(QDialog):
    """Dialog für Einstellungen eines Audio-Geräts:
       - Sample-Rate
       - Kanäle
       - Bitrate
       - Lautstärke + Mute
    """

    def __init__(self, device: QAudioDeviceInfo, is_input: bool,
                 initial_volume: float = 0.25, parent=None):
        super().__init__(parent)

        self._device = device
        self._is_input = is_input
        self._selected_format = None   # QAudioFormat nach OK
        self._selected_volume = None   # float 0.0–1.0 nach OK

        self._muted = False
        self._last_volume_percent = 25

        dev_name = device.deviceName()
        self.setWindowTitle(f"Einstellungen – {dev_name}")

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel(f"<b>Gerät:</b> {dev_name}"))
        layout.addWidget(QLabel(
            f"<b>Typ:</b> {'Input (Mikrofon)' if is_input else 'Output (Lautsprecher)'}"
        ))

        # Bevorzugtes Format als Basis
        pref_fmt = device.preferredFormat()
        self._pref_format = pref_fmt

        # --- Sample-Rate-Auswahl ---
        rates = device.supportedSampleRates()
        layout.addWidget(QLabel("Sample-Rate (Hz):"))
        self.rate_combo = QComboBox()
        for r in rates:
            self.rate_combo.addItem(str(r), r)
        if pref_fmt.sampleRate() in rates:
            idx = rates.index(pref_fmt.sampleRate())
            self.rate_combo.setCurrentIndex(idx)
        layout.addWidget(self.rate_combo)

        # --- Kanalanzahl-Auswahl ---
        channels = device.supportedChannelCounts()
        layout.addWidget(QLabel("Kanäle:"))
        self.channels_combo = QComboBox()
        for c in channels:
            self.channels_combo.addItem(str(c), c)
        if pref_fmt.channelCount() in channels:
            idx = channels.index(pref_fmt.channelCount())
            self.channels_combo.setCurrentIndex(idx)
        layout.addWidget(self.channels_combo)

        # --- Bitrate-Anzeige ---
        self.bitrate_label = QLabel("Bitrate: –")
        layout.addWidget(self.bitrate_label)

        self.rate_combo.currentIndexChanged.connect(self.update_bitrate)
        self.channels_combo.currentIndexChanged.connect(self.update_bitrate)

        # --- Lautstärke-Regler + Mute ---
        layout.addSpacing(10)
        self.volume_label = QLabel()
        layout.addWidget(self.volume_label)

        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)

        # Standard = 25 %
        initial_volume = max(0.0, min(1.0, initial_volume))
        vol_percent = int(initial_volume * 100) or 25
        self.volume_slider.setValue(vol_percent)
        layout.addWidget(self.volume_slider)

        self.volume_slider.valueChanged.connect(self.on_slider_changed)
        self.update_volume_label()

        self.mute_button = QPushButton("Mute")
        layout.addWidget(self.mute_button)
        self.mute_button.clicked.connect(self.toggle_mute)

        # Info
        layout.addSpacing(10)
        layout.addWidget(QLabel(
            f"Bevorzugtes Format:<br>"
            f"- Codec: {pref_fmt.codec()}<br>"
            f"- Sample-Size: {pref_fmt.sampleSize()} Bit"
        ))

        layout.addSpacing(10)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.update_bitrate()

    # --- Lautstärke / Mute ---
    def on_slider_changed(self, value: int):
        if value > 0 and self._muted:
            self._muted = False
            self.mute_button.setText("Mute")
        self.update_volume_label()

    def update_volume_label(self):
        percent = self.volume_slider.value()
        base = "Mikrofon" if self._is_input else "Lautsprecher"
        if percent == 0 or self._muted:
            self.volume_label.setText(f"Lautstärke ({base}): 0 % (stumm)")
        else:
            self.volume_label.setText(f"Lautstärke ({base}): {percent} %")

    def toggle_mute(self):
        if not self._muted:
            self._muted = True
            self._last_volume_percent = max(1, self.volume_slider.value())
            self.volume_slider.setValue(0)
            self.mute_button.setText("Unmute")
        else:
            self._muted = False
            self.volume_slider.setValue(self._last_volume_percent)
            self.mute_button.setText("Mute")
        self.update_volume_label()

    # --- Bitrate ---
    def update_bitrate(self):
        rate = self.rate_combo.currentData()
        ch = self.channels_combo.currentData()

        if rate is None or ch is None or rate == 0 or ch == 0:
            self.bitrate_label.setText("Bitrate: –")
            return

        bits_per_sample = self._pref_format.sampleSize()
        bitrate_bps = int(rate) * int(ch) * int(bits_per_sample)
        bitrate_kbps = bitrate_bps / 1000.0

        self.bitrate_label.setText(
            f"Bitrate (ungepackt PCM): ca. {bitrate_kbps:.1f} kbit/s"
        )

    # --- OK -> Werte übernehmen ---
    def accept(self):
        fmt = QAudioFormat(self._pref_format)  # Kopie

        rate = self.rate_combo.currentData()
        if rate is not None:
            fmt.setSampleRate(int(rate))

        ch = self.channels_combo.currentData()
        if ch is not None:
            fmt.setChannelCount(int(ch))

        self._selected_format = fmt

        if self._muted or self.volume_slider.value() == 0:
            self._selected_volume = 0.0
        else:
            self._selected_volume = self.volume_slider.value() / 100.0

        super().accept()

    def selected_format(self) -> QAudioFormat:
        return self._selected_format

    def selected_volume(self) -> float:
        return self._selected_volume


# ----------------------------------------------------------------------
# Hauptfenster
# ----------------------------------------------------------------------
class AudioDeviceSelector(QMainWindow):
    # ---------- Default Mapping ----------
    @staticmethod
    def default_char_freq_map():
        mapping = {}

        # A-Z -> 400 Hz + 20 * index
        for i in range(26):
            ch = chr(ord('A') + i)
            mapping[ch] = 400.0 + 20.0 * i

        # 0-9 -> 900 Hz + 20 * index
        for i in range(10):
            ch = chr(ord('0') + i)
            mapping[ch] = 900.0 + 20.0 * i

        # Satzzeichen: Komma, Strich, Semikolon, & , ?, !, =, <, >
        puncts = [' ', '@', '_', ',', '-', ';', '&', '?', '!', '=', '<', '>']
        base = 1300.0
        step = 20.0
        for i, ch in enumerate(puncts):
            mapping[ch] = base + step * i

        # Punkt
        mapping['.'] = base + step * len(puncts)
        
        return mapping

    def __init__(self, parent=None):
        super().__init__(parent)

        self.setWindowTitle("Audio-Geräte & 2x Input-Spektrometer mit Modem-Funktion")

        # Standard: 25%
        self.input_format1 = None
        self.input_format2 = None
        self.output_format = None

        self.input_volume1 = 0.25
        self.input_volume2 = 0.25
        self.output_volume = 0.25

        # Text-Ton-Parameter
        self.symbol_duration_ms = 100
        self.pause_duration_ms = 100

        # Zeichen→Frequenz Mapping
        self.char_freq_map = self.default_char_freq_map()

        # Audio-Objekte
        self.audio_input1 = None
        self.audio_input2 = None
        self.audio_output = None

        self._tone_buffer = None  # für Testtöne / Text-Töne

        # Input 1
        self._input_io1 = None
        self._input_buffer1 = bytearray()
        self._input_timer1 = QTimer(self)
        self._input_timer1.setInterval(50)
        self._input_timer1.timeout.connect(self.update_input_spectrum1)

        # Input 2
        self._input_io2 = None
        self._input_buffer2 = bytearray()
        self._decode_buffer2 = bytearray()
        self._input_timer2 = QTimer(self)
        self._input_timer2.setInterval(50)
        self._input_timer2.timeout.connect(self.update_input_spectrum2)
        self.decoded_buffer2 = ""

        central = QWidget()
        self.setCentralWidget(central)

        layout = QVBoxLayout(central)

        # --- Refresh Button oben ---
        top_layout = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh Geräte")
        top_layout.addWidget(self.refresh_btn)
        top_layout.addStretch()
        layout.addLayout(top_layout)
        self.refresh_btn.clicked.connect(self.on_refresh_clicked)

        # --- Aufnahmegerät 1 ---
        input1_layout = QHBoxLayout()
        input1_label = QLabel("Aufnahmegerät 1 (Input 1):")
        self.input_combo1 = QComboBox()
        self.input_settings_btn1 = QPushButton("Einstellungen...")

        input1_layout.addWidget(input1_label)
        input1_layout.addWidget(self.input_combo1)
        input1_layout.addWidget(self.input_settings_btn1)

        # --- Aufnahmegerät 2 ---
        input2_layout = QHBoxLayout()
        input2_label = QLabel("Aufnahmegerät 2 (Input 2):")
        self.input_combo2 = QComboBox()
        self.input_settings_btn2 = QPushButton("Einstellungen...")

        input2_layout.addWidget(input2_label)
        input2_layout.addWidget(self.input_combo2)
        input2_layout.addWidget(self.input_settings_btn2)

        # --- Ausgabegerät ---
        output_layout = QHBoxLayout()
        output_label = QLabel("Ausgabegerät (Output – 2. Soundkarte):")
        self.output_combo = QComboBox()
        self.output_settings_btn = QPushButton("Einstellungen...")

        output_layout.addWidget(output_label)
        output_layout.addWidget(self.output_combo)
        output_layout.addWidget(self.output_settings_btn)

        layout.addLayout(input1_layout)
        layout.addLayout(input2_layout)
        layout.addLayout(output_layout)

        # Button für Testtöne
        self.test_tone_btn = QPushButton("3 Testtöne: 120 / 160 / 180 Hz")
        layout.addWidget(self.test_tone_btn)
        self.test_tone_btn.clicked.connect(self.play_test_tones)

        # Spektrometer 1: Input 1
        layout.addSpacing(10)
        layout.addWidget(QLabel("Spektrometer 1 (Input 1, normal):"))
        self.spectrum_widget1 = SpectrumWidget(
            color=QColor(0, 255, 0),
            highlight_freqs=[]
        )
        layout.addWidget(self.spectrum_widget1)

        # Peak-Level-Meter für Input 1
        self.level_bar1 = QProgressBar()
        self.level_bar1.setRange(0, 100)
        self.level_bar1.setFormat("Pegel Input 1: %p%")
        layout.addWidget(self.level_bar1)

        # Spektrometer 2: Input 2 mit farbigen 120/160/180 Hz
        layout.addSpacing(5)
        layout.addWidget(QLabel("Spektrometer 2 (Input 2, 120/160/180 Hz hervorgehoben):"))
        self.spectrum_widget2 = SpectrumWidget(
            color=QColor(0, 128, 255),
            highlight_freqs=[
                (120.0, 5.0, QColor(255, 0, 0)),
                (160.0, 5.0, QColor(255, 255, 0)),
                (180.0, 5.0, QColor(0, 255, 255)),
            ]
        )
        layout.addWidget(self.spectrum_widget2)

        # Peak-Level-Meter für Input 2
        self.level_bar2 = QProgressBar()
        self.level_bar2.setRange(0, 100)
        self.level_bar2.setFormat("Pegel Input 2: %p%")
        layout.addWidget(self.level_bar2)

        # --- Textbereiche unter den Spektrometern ---
        layout.addSpacing(10)
        layout.addWidget(QLabel("Mehrzeiliger Text (Log / Notizen / Decoding-Ausgabe):"))
        self.text_multi = QTextEdit()
        self.text_multi.setPlaceholderText("Hier erscheinen Logs und dekodierte Texte...")
        layout.addWidget(self.text_multi)

        layout.addSpacing(5)
        layout.addWidget(QLabel("Text zum Senden (Buchstaben -> Töne):"))
        self.text_send = QTextEdit()
        self.text_send.setPlaceholderText("Gib hier den Text ein, der in Töne umgesetzt werden soll...")
        self.text_send.setFixedHeight(60)
        layout.addWidget(self.text_send)

        # Send + Exit + Mapping-Button
        send_layout = QHBoxLayout()
        self.send_button = QPushButton("Send")
        self.exit_button = QPushButton("Exit")
        self.mapping_button = QPushButton("Mapping konfigurieren...")

        send_layout.addWidget(self.send_button)
        send_layout.addWidget(self.exit_button)
        send_layout.addStretch()
        send_layout.addWidget(self.mapping_button)

        layout.addLayout(send_layout)

        self.send_button.clicked.connect(self.on_send_clicked)
        self.exit_button.clicked.connect(self.close)
        self.mapping_button.clicked.connect(self.open_mapping_dialog)

        self.fill_audio_devices()

        # Signals
        self.input_combo1.currentIndexChanged.connect(self.on_input1_changed)
        self.input_combo2.currentIndexChanged.connect(self.on_input2_changed)
        self.output_combo.currentIndexChanged.connect(self.on_output_changed)

        self.input_settings_btn1.clicked.connect(self.open_input1_settings)
        self.input_settings_btn2.clicked.connect(self.open_input2_settings)
        self.output_settings_btn.clicked.connect(self.open_output_settings)

    # ----------------------------------------------------
    # Mapping-Dialog
    # ----------------------------------------------------
    def open_mapping_dialog(self):
        dlg = FreqMappingDialog(self.char_freq_map, parent=self)
        if dlg.exec_() == QDialog.Accepted:
            new_mapping = dlg.mapping()
            if new_mapping:
                self.char_freq_map = new_mapping
                self.text_multi.append("Mapping aktualisiert.")

    # ----------------------------------------------------
    # Geräte-Liste füllen
    # ----------------------------------------------------
    def fill_audio_devices(self):
        # Aufnahmegeräte -> beide Combos
        self.input_combo1.clear()
        self.input_combo2.clear()

        input_devices = QAudioDeviceInfo.availableDevices(QAudio.AudioInput)
        seen_input_names = set()
        for dev in input_devices:
            name = dev.deviceName()
            if name in seen_input_names:
                continue
            seen_input_names.add(name)
            self.input_combo1.addItem(name, dev)
            self.input_combo2.addItem(name, dev)

        if self.input_combo2.count() >= 2:
            self.input_combo2.setCurrentIndex(1)

        # Ausgabegeräte
        self.output_combo.clear()
        output_devices = QAudioDeviceInfo.availableDevices(QAudio.AudioOutput)
        seen_output_names = set()
        for dev in output_devices:
            name = dev.deviceName()
            if name in seen_output_names:
                continue
            seen_output_names.add(name)
            self.output_combo.addItem(name, dev)

    def on_refresh_clicked(self):
        old_in1 = self.input_combo1.currentText()
        old_in2 = self.input_combo2.currentText()
        old_out = self.output_combo.currentText()

        self.fill_audio_devices()

        idx = self.input_combo1.findText(old_in1)
        if idx >= 0:
            self.input_combo1.setCurrentIndex(idx)
        idx = self.input_combo2.findText(old_in2)
        if idx >= 0:
            self.input_combo2.setCurrentIndex(idx)
        idx = self.output_combo.findText(old_out)
        if idx >= 0:
            self.output_combo.setCurrentIndex(idx)

        self.apply_input1_settings()
        self.apply_input2_settings()
        self.apply_output_settings()

    def _current_input_device1(self) -> QAudioDeviceInfo:
        idx = self.input_combo1.currentIndex()
        return self.input_combo1.itemData(idx) if idx >= 0 else None

    def _current_input_device2(self) -> QAudioDeviceInfo:
        idx = self.input_combo2.currentIndex()
        return self.input_combo2.itemData(idx) if idx >= 0 else None

    def _current_output_device(self) -> QAudioDeviceInfo:
        idx = self.output_combo.currentIndex()
        return self.output_combo.itemData(idx) if idx >= 0 else None

    def on_input1_changed(self, index: int):
        dev = self.input_combo1.itemData(index)
        if dev is not None:
            print("Gewähltes Aufnahmegerät 1:", dev.deviceName())
            self.apply_input1_settings()

    def on_input2_changed(self, index: int):
        dev = self.input_combo2.itemData(index)
        if dev is not None:
            print("Gewähltes Aufnahmegerät 2:", dev.deviceName())
            self.apply_input2_settings()

    def on_output_changed(self, index: int):
        dev = self.output_combo.itemData(index)
        if dev is not None:
            print("Gewähltes Ausgabegerät:", dev.deviceName())
            self.apply_output_settings()

    # ----------------------------------------------------
    # Einstellungen anwenden – Input 1
    # ----------------------------------------------------
    def apply_input1_settings(self):
        dev = self._current_input_device1()
        if dev is None:
            return

        if self.audio_input1 is not None:
            self._input_timer1.stop()
            self.audio_input1.stop()
            self.audio_input1.deleteLater()
            self.audio_input1 = None
            self._input_io1 = None
            self._input_buffer1.clear()

        fmt = self.input_format1 or dev.preferredFormat()
        self.audio_input1 = QAudioInput(dev, fmt, self)
        self.audio_input1.setVolume(self.input_volume1)

        print("[Input1] Anwendung:",
              "Rate =", fmt.sampleRate(),
              "Hz, Kanäle =", fmt.channelCount(),
              ", Lautstärke =", f"{self.input_volume1*100:.0f}%")

        self._input_io1 = self.audio_input1.start()
        self._input_buffer1.clear()
        self._input_timer1.start()

    # ----------------------------------------------------
    # Einstellungen anwenden – Input 2
    # ----------------------------------------------------
    def apply_input2_settings(self):
        dev = self._current_input_device2()
        if dev is None:
            return

        if self.audio_input2 is not None:
            self._input_timer2.stop()
            self.audio_input2.stop()
            self.audio_input2.deleteLater()
            self.audio_input2 = None
            self._input_io2 = None
            self._input_buffer2.clear()
            self._decode_buffer2.clear()
            self.decoded_buffer2 = ""

        fmt = self.input_format2 or dev.preferredFormat()
        self.audio_input2 = QAudioInput(dev, fmt, self)
        self.audio_input2.setVolume(self.input_volume2)

        print("[Input2] Anwendung:",
              "Rate =", fmt.sampleRate(),
              "Hz, Kanäle =", fmt.channelCount(),
              ", Lautstärke =", f"{self.input_volume2*100:.0f}%")

        self._input_io2 = self.audio_input2.start()
        self._input_buffer2.clear()
        self._decode_buffer2.clear()
        self.decoded_buffer2 = ""
        self._input_timer2.start()

    # ----------------------------------------------------
    # Einstellungen anwenden – Output
    # ----------------------------------------------------
    def apply_output_settings(self):
        dev = self._current_output_device()
        if dev is None:
            return

        if self.audio_output is not None:
            self.audio_output.stop()
            self.audio_output.deleteLater()
            self.audio_output = None

        fmt = self.output_format or dev.preferredFormat()
        self.audio_output = QAudioOutput(dev, fmt, self)
        self.audio_output.setVolume(self.output_volume)

        print("[Output] Anwendung:",
              "Rate =", fmt.sampleRate(),
              "Hz, Kanäle =", fmt.channelCount(),
              ", Lautstärke =", f"{self.output_volume*100:.0f}%")

    # ----------------------------------------------------
    # Einstellungsdialog öffnen
    # ----------------------------------------------------
    def open_input1_settings(self):
        dev = self._current_input_device1()
        if dev is None:
            QMessageBox.warning(self, "Kein Gerät", "Bitte zuerst Aufnahmegerät 1 auswählen.")
            return

        dlg = DeviceSettingsDialog(dev, is_input=True,
                                   initial_volume=self.input_volume1,
                                   parent=self)
        if dlg.exec_() == QDialog.Accepted:
            fmt = dlg.selected_format()
            vol = dlg.selected_volume()
            if fmt is not None:
                self.input_format1 = fmt
            if vol is not None:
                self.input_volume1 = vol
            self.apply_input1_settings()

    def open_input2_settings(self):
        dev = self._current_input_device2()
        if dev is None:
            QMessageBox.warning(self, "Kein Gerät", "Bitte zuerst Aufnahmegerät 2 auswählen.")
            return

        dlg = DeviceSettingsDialog(dev, is_input=True,
                                   initial_volume=self.input_volume2,
                                   parent=self)
        if dlg.exec_() == QDialog.Accepted:
            fmt = dlg.selected_format()
            vol = dlg.selected_volume()
            if fmt is not None:
                self.input_format2 = fmt
            if vol is not None:
                self.input_volume2 = vol
            self.apply_input2_settings()

    def open_output_settings(self):
        dev = self._current_output_device()
        if dev is None:
            QMessageBox.warning(self, "Kein Gerät", "Bitte zuerst ein Ausgabegerät auswählen.")
            return

        dlg = DeviceSettingsDialog(dev, is_input=False,
                                   initial_volume=self.output_volume,
                                   parent=self)
        if dlg.exec_() == QDialog.Accepted:
            fmt = dlg.selected_format()
            vol = dlg.selected_volume()
            if fmt is not None:
                self.output_format = fmt
            if vol is not None:
                self.output_volume = vol
            self.apply_output_settings()

    # ----------------------------------------------------
    # 3 Testtöne 120 / 160 / 180 Hz (nur Demo)
    # ----------------------------------------------------
    def play_test_tones(self):
        dev = self._current_output_device()
        if dev is None:
            QMessageBox.warning(self, "Kein Ausgabegerät", "Bitte zuerst ein Ausgabegerät auswählen.")
            return

        if self.audio_output is None:
            self.apply_output_settings()
        if self.audio_output is None:
            QMessageBox.warning(self, "Fehler", "QAudioOutput konnte nicht erzeugt werden.")
            return

        fmt = self.audio_output.format()

        if fmt.sampleSize() != 16 or fmt.sampleType() != QAudioFormat.SignedInt:
            QMessageBox.warning(
                self,
                "Format nicht unterstützt",
                "Die Testtöne sind nur für 16-Bit Signed PCM implementiert."
            )
            return

        sample_rate = fmt.sampleRate()
        channels = fmt.channelCount()

        tone_duration_ms = 500
        pause_duration_ms = 500
        frequencies = [120.0, 160.0, 180.0]

        data = QByteArray()
        amplifier = 0.5

        for i, freq in enumerate(frequencies):
            num_samples_tone = int(sample_rate * tone_duration_ms / 1000.0)
            for n in range(num_samples_tone):
                t = n / float(sample_rate)
                value = math.sin(2.0 * math.pi * freq * t)
                sample = int(amplifier * 32767 * value)
                for _ in range(channels):
                    data += struct.pack("<h", sample)

            if i != len(frequencies) - 1:
                num_samples_pause = int(sample_rate * pause_duration_ms / 1000.0)
                for _ in range(num_samples_pause):
                    sample = 0
                    for _ch in range(channels):
                        data += struct.pack("<h", sample)

        pcm_bytes = bytes(data)

        # Anzeige im 2. Spektrometer
        self._analyze_and_show_spectrum(fmt, pcm_bytes, self.spectrum_widget2, None)

        self._tone_buffer = QBuffer(self)
        self._tone_buffer.setData(data)
        self._tone_buffer.open(QBuffer.ReadOnly)

        self.audio_output.stop()
        self.audio_output.start(self._tone_buffer)

        print("Testtöne 120 / 160 / 180 Hz werden abgespielt.")

    # ----------------------------------------------------
    # Text -> Töne -> 2. Soundkarte + Spektrometer + Decoding
    # ----------------------------------------------------
    def on_send_clicked(self):
        text = self.text_send.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "Hinweis", "Bitte Text zum Senden eingeben.")
            return

        dev = self._current_output_device()
        if dev is None:
            QMessageBox.warning(self, "Kein Ausgabegerät", "Bitte zuerst ein Ausgabegerät auswählen.")
            return

        if self.audio_output is None:
            self.apply_output_settings()
        if self.audio_output is None:
            QMessageBox.warning(self, "Fehler", "QAudioOutput konnte nicht erzeugt werden.")
            return

        fmt = self.audio_output.format()
        if fmt.sampleSize() != 16 or fmt.sampleType() != QAudioFormat.SignedInt:
            QMessageBox.warning(
                self,
                "Format nicht unterstützt",
                "Text-Töne sind nur für 16-Bit Signed PCM implementiert."
            )
            return

        pcm_bytes = self._encode_text_to_pcm(text, fmt)
        self._analyze_and_show_spectrum(fmt, pcm_bytes, self.spectrum_widget1, self.level_bar1)
        self._analyze_and_show_spectrum(fmt, pcm_bytes, self.spectrum_widget2, self.level_bar2)
        
        # Visualisierung im 2. Spektrometer
        #self._analyze_and_show_spectrum(fmt, pcm_bytes, self.spectrum_widget2, None)

        # Töne abspielen
        self._tone_buffer = QBuffer(self)
        self._tone_buffer.setData(QByteArray(pcm_bytes))
        self._tone_buffer.open(QBuffer.ReadOnly)

        self.audio_output.stop()
        self.audio_output.start(self._tone_buffer)

        # "ideale" Decodierung direkt aus den PCM-Daten
        decoded = self._decode_pcm_to_text(fmt, pcm_bytes)
        self.text_multi.append(f"Gesendeter Text:   {text}")
        self.text_multi.append(f"Dekodierter Text (ideal): {decoded}")
        self.text_multi.append("")

        print("Text als Töne gesendet und dekodiert.")

    def _char_to_frequency(self, ch: str):
        if ch == ' ':
            return None
        # Versuche Großbuchstabe, dann Originalzeichen
        c = ch.upper()
        freq = self.char_freq_map.get(c)
        if freq is None:
            freq = self.char_freq_map.get(ch)
        return freq

    def _encode_text_to_pcm(self, text: str, fmt: QAudioFormat) -> bytes:
        sample_rate = fmt.sampleRate()
        channels = fmt.channelCount()
        data = QByteArray()
        amplifier = 0.4

        tone_ms = self.symbol_duration_ms
        pause_ms = self.pause_duration_ms

        for ch in text:
            freq = self._char_to_frequency(ch)
            if freq is None:
                # nur Pause
                self._append_silence(data, sample_rate, channels, tone_ms + pause_ms)
                continue

            num_samples_tone = int(sample_rate * tone_ms / 1000.0)
            for n in range(num_samples_tone):
                t = n / float(sample_rate)
                value = math.sin(2.0 * math.pi * freq * t)
                sample = int(amplifier * 32767 * value)
                for _ in range(channels):
                    data += struct.pack("<h", sample)

            # Pause
            self._append_silence(data, sample_rate, channels, pause_ms)

        return bytes(data)

    def _append_silence(self, data: QByteArray, sample_rate: int, channels: int, duration_ms: int):
        num_samples = int(sample_rate * duration_ms / 1000.0)
        for _ in range(num_samples):
            sample = 0
            for _ch in range(channels):
                data += struct.pack("<h", sample)

    # PCM -> Text Dekodierung (ideal, nicht über Mikro)
    def _decode_pcm_to_text(self, fmt: QAudioFormat, pcm_bytes: bytes) -> str:
        sample_rate = fmt.sampleRate()
        channels = fmt.channelCount()

        samples = np.frombuffer(pcm_bytes, dtype="<i2")
        if channels > 1:
            samples = samples[::channels]

        tone_ms = self.symbol_duration_ms
        pause_ms = self.pause_duration_ms
        symbol_samples = int(sample_rate * tone_ms / 1000.0)
        period_samples = int(sample_rate * (tone_ms + pause_ms) / 1000.0)

        n_symbols = len(samples) // period_samples
        result_chars = []

        inv_map = dict((freq, ch) for ch, freq in self.char_freq_map.items())

        for i in range(n_symbols):
            start = i * period_samples
            end = start + symbol_samples
            if end > len(samples):
                break
            segment = samples[start:end]

            peak = float(np.max(np.abs(segment)))
            if peak < 500:
                result_chars.append(' ')
                continue

            ch = self._decode_samples_to_char(segment, sample_rate, inv_map)
            result_chars.append(ch)

        return "".join(result_chars).strip()

    def _decode_samples_to_char(self, samples: np.ndarray, sample_rate: int, inv_map: dict) -> str:
        if samples.size == 0:
            return '?'

        window = np.hanning(samples.size)
        windowed = samples * window
        spectrum = np.fft.rfft(windowed)
        magnitudes = np.abs(spectrum)
        if magnitudes.size == 0:
            return '?'

        peak_bin = int(np.argmax(magnitudes))
        freq_est = peak_bin * sample_rate / samples.size

        best_ch = '?'
        best_diff = float('inf')
        for f, ch in inv_map.items():
            diff = abs(freq_est - f)
            if diff < best_diff:
                best_diff = diff
                best_ch = ch

        if best_diff > 40.0:
            best_ch = '?'

        return best_ch

    # ----------------------------------------------------
    # Spektrum-Analyse – generisch für ein Ziel-Spektrometer + optional Pegel
    # ----------------------------------------------------
    def _analyze_and_show_spectrum(self, fmt: QAudioFormat, pcm_bytes: bytes,
                                   target_widget: SpectrumWidget,
                                   level_bar: QProgressBar):
        if fmt.sampleSize() != 16 or fmt.sampleType() != QAudioFormat.SignedInt:
            return
        if not pcm_bytes:
            return

        channels = fmt.channelCount()
        sample_rate = fmt.sampleRate()

        samples = np.frombuffer(pcm_bytes, dtype="<i2")
        if channels > 1:
            samples = samples[::channels]

        if samples.size < 512:
            return

        # Peak-Pegel
        if level_bar is not None:
            peak = float(np.max(np.abs(samples))) / 32767.0
            peak = max(0.0, min(1.0, peak))
            level_bar.setValue(int(peak * 100))

        window = np.hanning(samples.size)
        windowed = samples * window
        spectrum = np.fft.rfft(windowed)
        magnitudes = np.abs(spectrum)

        eps = 1e-12
        mags_db = 20.0 * np.log10(magnitudes + eps)

        max_db = np.max(mags_db)
        min_db = max_db - 60.0
        mags_norm = np.clip((mags_db - min_db) / (max_db - min_db + eps), 0.0, 1.0)

        n_bars = 64
        length = mags_norm.size

        if length <= n_bars:
            mags = mags_norm
            freqs = [
                k * sample_rate / samples.size
                for k in range(length)
            ]
        else:
            mags = []
            freqs = []
            step = max(1, length // n_bars)
            N = samples.size
            for i in range(n_bars):
                start = i * step
                end = min((i + 1) * step, length)
                chunk = mags_norm[start:end]
                if chunk.size == 0:
                    mags.append(0.0)
                    freqs.append(0.0)
                else:
                    mags.append(float(chunk.mean()))
                    center_bin = (start + end - 1) / 2.0
                    freq = center_bin * sample_rate / N
                    freqs.append(freq)

        target_widget.set_spectrum(mags, freqs)

    # ----------------------------------------------------
    # Mikrofon -> Spektrometer 1
    # ----------------------------------------------------
    def update_input_spectrum1(self):
        if self.audio_input1 is None or self._input_io1 is None:
            return

        bytes_avail = self._input_io1.bytesAvailable()
        if bytes_avail <= 0:
            return

        chunk_size = min(bytes_avail, 4096)
        data = self._input_io1.read(chunk_size)
        if not data:
            return

        self._input_buffer1.extend(data)

        fmt = self.audio_input1.format()
        bytes_per_sample = (fmt.sampleSize() // 8) * fmt.channelCount()
        required_samples = 2048
        required_bytes = required_samples * bytes_per_sample

        if len(self._input_buffer1) < required_bytes:
            return

        buf = self._input_buffer1[-required_bytes:]
        self._analyze_and_show_spectrum(fmt, bytes(buf), self.spectrum_widget1, self.level_bar1)

    # ----------------------------------------------------
    # Mikrofon -> Spektrometer 2 + Live-Decoding
    # ----------------------------------------------------
    def update_input_spectrum2(self):
        if self.audio_input2 is None or self._input_io2 is None:
            return

        bytes_avail = self._input_io2.bytesAvailable()
        if bytes_avail <= 0:
            return

        chunk_size = min(bytes_avail, 4096)
        data = self._input_io2.read(chunk_size)
        if not data:
            return

        # Für Spektrometer
        self._input_buffer2.extend(data)

        fmt = self.audio_input2.format()
        bytes_per_sample = (fmt.sampleSize() // 8) * fmt.channelCount()
        required_samples = 2048
        required_bytes = required_samples * bytes_per_sample

        if len(self._input_buffer2) >= required_bytes:
            buf = self._input_buffer2[-required_bytes:]
            self._analyze_and_show_spectrum(fmt, bytes(buf), self.spectrum_widget2, self.level_bar2)

        # Für Decoder-Stream
        self._decode_buffer2.extend(data)
        self._try_decode_from_input2(fmt)

    def _try_decode_from_input2(self, fmt: QAudioFormat):
        """Versucht, aus dem laufenden Stream von Input 2 Symbole zu dekodieren."""
        sample_rate = fmt.sampleRate()
        channels = fmt.channelCount()
        bytes_per_sample = (fmt.sampleSize() // 8) * channels

        tone_ms = self.symbol_duration_ms
        pause_ms = self.pause_duration_ms
        symbol_samples = int(sample_rate * tone_ms / 1000.0)
        period_samples = int(sample_rate * (tone_ms + pause_ms) / 1000.0)

        symbol_bytes = symbol_samples * bytes_per_sample
        period_bytes = period_samples * bytes_per_sample

        if period_bytes <= 0:
            return

        inv_map = dict((freq, ch) for ch, freq in self.char_freq_map.items())

        # So lange genug Daten für mindestens 1 Symbol+Pause vorhanden sind:
        while len(self._decode_buffer2) >= period_bytes:
            segment_bytes = self._decode_buffer2[:symbol_bytes]
            del self._decode_buffer2[:period_bytes]

            # In Samples konvertieren
            samples = np.frombuffer(segment_bytes, dtype="<i2")
            if channels > 1:
                samples = samples[::channels]
            if samples.size == 0:
                continue

            peak = float(np.max(np.abs(samples)))
            if peak < 500:  # Stille
                self.decoded_buffer2 += ' '
            else:
                ch = self._decode_samples_to_char(samples, sample_rate, inv_map)
                self.decoded_buffer2 += ch

            # Ausgabe aktualisieren
            self.text_multi.append(f"Input2 dekodiert: {self.decoded_buffer2}")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = AudioDeviceSelector()
    win.resize(1150, 850)
    win.show()
    sys.exit(app.exec_())
