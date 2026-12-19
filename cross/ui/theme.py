from __future__ import annotations

from dataclasses import dataclass

from ..win11_style import get_windows_accent_hex, resolve_is_dark


@dataclass(frozen=True)
class FluentPalette:
    is_dark: bool
    window_bg: str
    card_bg: str
    card_bg_hover: str
    input_bg: str
    border: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_tertiary: str
    accent: str
    accent_text: str
    good: str
    warn: str
    danger: str
    notch_bg: tuple[int, int, int, int]
    notch_border: tuple[int, int, int, int]


def get_fluent_palette(theme_pref: str = "system") -> FluentPalette:
    dark = resolve_is_dark(theme_pref)
    accent = get_windows_accent_hex("#60CDFF" if dark else "#0067C0")
    if dark:
        return FluentPalette(
            is_dark=True,
            window_bg="#202020",
            card_bg="#2B2B2B",
            card_bg_hover="#333333",
            input_bg="#1E1E1E",
            border="#383838",
            border_strong="#4A4A4A",
            text_primary="#FFFFFF",
            text_secondary="#C5C5C5",
            text_tertiary="#8A8A8A",
            accent=accent,
            accent_text="#0F0F0F",
            good="#6CCB5F",
            warn="#FCE100",
            danger="#FF99A4",
            notch_bg=(28, 28, 28, 232),
            notch_border=(72, 72, 72, 180),
        )
    return FluentPalette(
        is_dark=False,
        window_bg="#F3F3F3",
        card_bg="#FFFFFF",
        card_bg_hover="#F9F9F9",
        input_bg="#FFFFFF",
        border="#E5E5E5",
        border_strong="#CFCFCF",
        text_primary="#1A1A1A",
        text_secondary="#5C5C5C",
        text_tertiary="#848484",
        accent=accent,
        accent_text="#FFFFFF",
        good="#0F7B0F",
        warn="#9D5D00",
        danger="#C42B1C",
        notch_bg=(249, 249, 249, 236),
        notch_border=(210, 210, 210, 210),
    )


def build_fluent_stylesheet(p: FluentPalette) -> str:
    return f"""
    QWidget {{
        background-color: {p.window_bg};
        color: {p.text_primary};
        font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
        font-size: 13px;
    }}
    QScrollArea, QWidget#scrollContent {{
        background-color: transparent;
        border: none;
    }}
    QFrame#settingsCard {{
        background-color: {p.card_bg};
        border: 1px solid {p.border};
        border-radius: 8px;
    }}
    QLabel#pageTitle {{
        font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
        font-size: 24px;
        font-weight: 600;
        color: {p.text_primary};
    }}
    QLabel#sectionTitle {{
        font-size: 12px;
        font-weight: 600;
        color: {p.text_secondary};
    }}
    QLabel#cardTitle {{
        font-size: 13.5px;
        font-weight: 600;
        color: {p.text_primary};
        background-color: transparent;
    }}
    QLabel#cardDesc {{
        font-size: 12px;
        color: {p.text_secondary};
        background-color: transparent;
    }}
    QLabel#mono {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 11px;
        color: {p.text_secondary};
        background-color: transparent;
    }}
    QPushButton {{
        background-color: {p.card_bg};
        color: {p.text_primary};
        border: 1px solid {p.border_strong};
        border-radius: 5px;
        padding: 5px 14px;
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {p.card_bg_hover};
    }}
    QPushButton[accent="true"] {{
        background-color: {p.accent};
        color: {p.accent_text};
        border-color: {p.accent};
        font-weight: 600;
    }}
    QPushButton#danger {{
        color: {p.danger};
        border-color: {p.danger};
    }}
    QLineEdit {{
        background-color: {p.input_bg};
        color: {p.text_primary};
        border: 1px solid {p.border_strong};
        border-bottom: 2px solid {p.border_strong};
        border-radius: 5px;
        padding: 6px 10px;
        font-size: 12.5px;
    }}
    QLineEdit:focus {{
        border-bottom: 2px solid {p.accent};
    }}
    QComboBox {{
        background-color: {p.card_bg};
        color: {p.text_primary};
        border: 1px solid {p.border_strong};
        border-radius: 5px;
        padding: 5px 10px;
        min-width: 140px;
        font-size: 12px;
    }}
    QPlainTextEdit {{
        background-color: {p.input_bg};
        color: {p.text_primary};
        border: 1px solid {p.border};
        border-radius: 6px;
        padding: 6px;
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 11px;
    }}
    QProgressBar {{
        background-color: {p.input_bg};
        border: 1px solid {p.border};
        border-radius: 4px;
        height: 8px;
        text-align: center;
    }}
    QProgressBar::chunk {{
        background-color: {p.accent};
        border-radius: 3px;
    }}
    QCheckBox {{
        spacing: 8px;
        background-color: transparent;
        font-size: 12.5px;
    }}
    """
