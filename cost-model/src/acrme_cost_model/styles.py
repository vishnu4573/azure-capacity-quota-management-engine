"""Shared openpyxl styles and sheet helpers for the cost-model workbook."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

FONT_NAME: Final[str] = "Arial"

F_TITLE: Final = Font(name=FONT_NAME, size=14, bold=True, color="FFFFFF")
F_SUBTITLE: Final = Font(name=FONT_NAME, size=10, italic=True, color="D9E1F2")
F_SEC: Final = Font(name=FONT_NAME, size=11, bold=True, color="1F4E78")
F_HDR: Final = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
F_DATA: Final = Font(name=FONT_NAME, size=10, color="000000")
F_INPUT: Final = Font(name=FONT_NAME, size=10, bold=True, color="0000FF")
F_LINK: Final = Font(name=FONT_NAME, size=10, color="008000")
F_TOTAL: Final = Font(name=FONT_NAME, size=10, bold=True, color="000000")
F_KPI_LBL: Final = Font(name=FONT_NAME, size=9, bold=True, color="595959")
F_KPI_VAL: Final = Font(name=FONT_NAME, size=14, bold=True, color="1F4E78")
F_PASS: Final = Font(name=FONT_NAME, size=10, bold=True, color="006100")
F_WARN: Final = Font(name=FONT_NAME, size=10, bold=True, color="9C0006")
F_NOTE: Final = Font(name=FONT_NAME, size=9, italic=True, color="595959")

FILL_NAVY: Final = PatternFill("solid", fgColor="1F4E78")
FILL_SUBHDR: Final = PatternFill("solid", fgColor="2F5597")
FILL_SEC: Final = PatternFill("solid", fgColor="D9E1F2")
FILL_ZEBRA: Final = PatternFill("solid", fgColor="F2F5FA")
FILL_TOTAL: Final = PatternFill("solid", fgColor="E9EDF4")
FILL_INPUT: Final = PatternFill("solid", fgColor="FFF2CC")
FILL_PASS: Final = PatternFill("solid", fgColor="C6EFCE")
FILL_WARN: Final = PatternFill("solid", fgColor="FFC7CE")
FILL_KPI: Final = PatternFill("solid", fgColor="F7F9FC")

_THIN: Final = Side(border_style="thin", color="BFBFBF")
_MED_NAVY: Final = Side(border_style="medium", color="1F4E78")
_DOUBLE_BOT: Final = Side(border_style="double", color="1F4E78")

B_CELL: Final = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
B_TOTAL: Final = Border(top=_THIN, bottom=_DOUBLE_BOT, left=_THIN, right=_THIN)
B_KPI: Final = Border(left=_MED_NAVY, right=_THIN, top=_THIN, bottom=_THIN)

AL_LEFT: Final = Alignment(horizontal="left", vertical="center", wrap_text=False)
AL_CENTER: Final = Alignment(horizontal="center", vertical="center", wrap_text=True)
AL_RIGHT: Final = Alignment(horizontal="right", vertical="center")

FMT_INT: Final[str] = "#,##0"
FMT_CURR: Final[str] = '$#,##0;($#,##0);"-"'
FMT_RATE: Final[str] = "$#,##0.000"
FMT_PCT: Final[str] = "0.0%"
FMT_MULT: Final[str] = '0.00"x"'


def style_banner(ws: Worksheet, title: str, subtitle: str, max_col: int) -> None:
    """Two merged navy banner rows (title, subtitle) across ``max_col`` columns."""
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max_col)
    c1 = ws.cell(1, 1, title)
    c2 = ws.cell(2, 1, subtitle)
    c1.font = F_TITLE
    c2.font = F_SUBTITLE
    c1.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    c2.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    for r in (1, 2):
        for c in range(1, max_col + 1):
            ws.cell(r, c).fill = FILL_NAVY
    ws.row_dimensions[1].height = 26
    ws.row_dimensions[2].height = 18


def style_header_row(ws: Worksheet, row_idx: int, headers: Sequence[str]) -> None:
    """Write a styled header row."""
    ws.row_dimensions[row_idx].height = 26
    for c_idx, header in enumerate(headers, 1):
        cell = ws.cell(row_idx, c_idx, header)
        cell.font = F_HDR
        cell.fill = FILL_SUBHDR
        cell.alignment = AL_CENTER
        cell.border = B_CELL


def style_total_row(
    ws: Worksheet,
    row: int,
    max_col: int,
    *,
    right_cols: Iterable[int] = (),
    center_cols: Iterable[int] = (),
    fill: PatternFill = FILL_TOTAL,
    formats: Mapping[int, str] | None = None,
) -> None:
    """Apply total-row styling to columns 1..max_col."""
    rights, centers, fmts = set(right_cols), set(center_cols), formats or {}
    for c in range(1, max_col + 1):
        cell = ws.cell(row, c)
        cell.font = F_TOTAL
        cell.fill = fill
        cell.border = B_TOTAL
        if c in rights:
            cell.alignment = AL_RIGHT
        elif c in centers:
            cell.alignment = AL_CENTER
        if c in fmts:
            cell.number_format = fmts[c]


def autofit_columns(ws: Worksheet, min_w: int = 10, max_w: int = 42) -> None:
    """Approximate column auto-fit, ignoring the banner rows."""
    for col in ws.columns:
        letter = get_column_letter(int(col[0].column or 1))
        best = min_w
        for cell in col:
            if cell.row in (1, 2) or cell.value is None:
                continue
            text = str(cell.value)
            best = max(best, 14) if text.startswith("=") else max(best, min(max_w, len(text) + 3))
        ws.column_dimensions[letter].width = best


def set_widths(ws: Worksheet, widths: Mapping[str, float]) -> None:
    """Set explicit column widths."""
    for letter, width in widths.items():
        ws.column_dimensions[letter].width = width
