import argparse
import re
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePath, PurePosixPath
from struct import error as StructError
from typing import BinaryIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

import xlrd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from xlrd.compdoc import CompDocError

from ilfa.model import Service, Visit


VISIT_FILENAME = re.compile(r"Визит\s*№\s*(\d+)\.xls", re.IGNORECASE)
PATIENT_ID_HEADERS = {"id пациента", "идентификатор пациента", "код пациента", "patient_id"}


def clean(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def patient_identifier(value) -> str | None:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return (str(value).strip() or None) if value is not None else None


def parse_day(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = clean(value)
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return datetime.strptime(raw.split()[0] if raw else "", "%d.%m.%Y").date()


def visit_number(value) -> int:
    number = Decimal(clean(value))
    if not number.is_finite() or number <= 0 or number != number.to_integral_value():
        raise ValueError("Некорректный номер визита")
    return int(number)


def patient_key(last, first) -> str:
    parts = [clean(last).casefold(), clean(first).casefold()]
    if not all(parts):
        raise ValueError("Не заполнены имя и фамилия")
    return " ".join(parts)


def amount(value) -> Decimal | None:
    raw = clean(value)
    if not raw:
        return None
    try:
        number = Decimal(raw.replace(" ", "").replace(",", "."))
        if not number.is_finite():
            raise ValueError("Некорректная сумма услуги")
        return number.quantize(Decimal(".01"))
    except InvalidOperation as exc:
        raise ValueError("Некорректная сумма услуги") from exc


def service_line(name, total, quantity=None) -> Service | None:
    label = clean(name)
    total = amount(total)
    if label or total is not None:
        units = None
        if clean(quantity):
            try:
                units = Decimal(clean(quantity).replace(" ", "").replace(",", "."))
                if not units.is_finite() or units <= 0:
                    raise ValueError("Количество услуги должно быть конечным и положительным")
                units = units.quantize(Decimal("0.0001"))
                if units <= 0:
                    raise ValueError("Количество услуги слишком мало")
            except InvalidOperation as exc:
                raise ValueError("Некорректное количество услуги") from exc
        return Service(label or None, total, units)
    return None


def read_xlsx(source: Path | BinaryIO, *, name: str | None = None) -> list[Visit]:
    fields = ("№", "Дата визита", "Фамилия", "Имя", "Наименование", "Сумма")
    visits = {}
    name = name or getattr(source, "name", "XLSX")
    try:
        workbook = load_workbook(source, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, ValueError, ZlibError) as exc:
        raise ValueError(f"{name}: не удалось прочитать сводный XLSX. {exc}") from exc
    try:
        sheet = workbook.active
        if sheet is None:
            raise ValueError(f"{name}: нет листа для импорта")
        rows = sheet.values
        header = next(rows, ())
        columns = [clean(v) for v in header]
        if missing := set(fields).difference(columns):
            raise ValueError(f"{name}: отсутствуют поля {', '.join(sorted(missing))}")
        indexes = [columns.index(field) for field in fields]
        quantity_index = columns.index("Количество") if "Количество" in columns else None
        id_index = next((i for i, name in enumerate(columns) if name.casefold() in PATIENT_ID_HEADERS), None)
        for row_number, row in enumerate(rows, start=2):
            if not any(clean(cell) for cell in row):
                continue
            num, visit_day, last, first, name, total = [row[i] for i in indexes]
            try:
                ident, day, patient = visit_number(num), parse_day(visit_day), patient_key(last, first)
                patient_id = patient_identifier(row[id_index]) if id_index is not None else None
                visit = visits.setdefault(ident, Visit(ident, day, patient, patient_id=patient_id))
                if (visit.day, visit.patient) != (day, patient) or (
                    visit.patient_id and patient_id and visit.patient_id != patient_id
                ):
                    raise ValueError(f"Конфликт данных для визита № {ident}")
                visit.patient_id = visit.patient_id or patient_id
                if line := service_line(name, total, row[quantity_index] if quantity_index is not None else None):
                    visit.services.append(line)
            except (ValueError, InvalidOperation) as exc:
                raise ValueError(f"{name}, строка {row_number}: {exc}") from exc
    except (BadZipFile, KeyError, OSError, ParseError, ZlibError) as exc:
        raise ValueError(f"{name}: не удалось прочитать строки XLSX. {exc}") from exc
    finally:
        workbook.close()
    return list(visits.values())


def read_xls(source: Path | BinaryIO, *, name: str | None = None) -> Visit:
    name = name or getattr(source, "name", "XLS")
    try:
        options = {"filename": source} if isinstance(source, Path) else {"file_contents": source.read()}
        with xlrd.open_workbook(**options, on_demand=True) as workbook:
            return _read_visit_sheet(workbook, name)
    except (ValueError, KeyError, IndexError, OSError, InvalidOperation, StructError,
            xlrd.XLRDError, CompDocError) as exc:
        raise ValueError(f"{name}: {exc}") from exc


def _read_visit_sheet(workbook, name: str) -> Visit:
    sheet = workbook.sheet_by_index(0)
    metadata = {}
    header = None
    for i in range(sheet.nrows):
        title = clean(sheet.cell_value(i, 0)).casefold().rstrip(":").rstrip()
        if title.startswith("наименов"):
            header = i
            break
        if title and sheet.ncols > 1:
            metadata[title] = sheet.cell(i, 1)

    fields = {"№", "дата визита", "фамилия", "имя"}
    if missing := fields.difference(metadata):
        raise ValueError(f"Не заполнена карточка: {', '.join(sorted(missing))}")
    number = visit_number(metadata["№"].value)
    filename = VISIT_FILENAME.fullmatch(PurePosixPath(name.replace("\\", "/")).name)
    if filename and int(filename[1]) != number:
        raise ValueError("Номер файла отличается от номера карточки")
    date_cell = metadata["дата визита"]
    value = date_cell.value
    if date_cell.ctype == xlrd.XL_CELL_DATE:
        value = xlrd.xldate_as_datetime(value, workbook.datemode)
    patient = patient_key(metadata["фамилия"].value, metadata["имя"].value)
    id_cell = next((cell for field, cell in metadata.items() if field in PATIENT_ID_HEADERS), None)
    visit = Visit(number, parse_day(value), patient,
                  patient_id=patient_identifier(id_cell.value) if id_cell else None)
    if header is None:
        return visit

    columns = [clean(v).casefold() for v in sheet.row_values(header)]
    if "сумма" not in columns:
        raise ValueError("В таблице услуг отсутствует колонка «Сумма»")
    total_index = columns.index("сумма")
    quantity_index = columns.index("количество") if "количество" in columns else None
    for i in range(header + 1, sheet.nrows):
        name = sheet.cell_value(i, 0)
        if clean(name).casefold().rstrip(":") in {"итого", "всего", "итого к оплате"}:
            continue
        if line := service_line(name, sheet.cell_value(i, total_index),
                                sheet.cell_value(i, quantity_index) if quantity_index is not None else None):
            visit.services.append(line)
    return visit


def read_xls_batch(paths: list[Path]) -> list[Visit]:
    files = set()
    for path in paths:
        if path.is_dir():
            files.update(file for file in path.rglob("*") if _is_xls_card(file) and file.is_file())
        else:
            files.add(path)
    if not files:
        raise ValueError("В указанной папке нет файлов .xls")
    visits = []
    for path in sorted(files):
        if path.suffix.lower() != ".xls":
            raise ValueError(f"{path.name}: ожидается файл .xls")
        visits.append(read_xls(path))
    return visits


def _is_xls_card(path: PurePath) -> bool:
    return path.suffix.lower() == ".xls" and not path.name.startswith(("~$", "._"))


def _read_xls_archive(source: BinaryIO, name: str) -> list[Visit]:
    try:
        with ZipFile(source) as archive:
            visits = []
            for entry in archive.infolist():
                member_path = PurePosixPath(entry.filename)
                if entry.is_dir() or not _is_xls_card(member_path):
                    continue
                with archive.open(entry) as card:
                    visits.append(read_xls(card, name=f"{name}/{entry.filename}"))
            if not visits:
                raise ValueError(f"{name}: в архиве нет карточек XLS")
            return visits
    except (BadZipFile, EOFError, OSError, RuntimeError, ZlibError) as exc:
        raise ValueError(f"{name}: не удалось прочитать ZIP. {exc}") from exc


def read_uploaded_visits(files: Sequence[tuple[str, BinaryIO]]) -> list[Visit]:
    if not files:
        raise ValueError("Выберите файлы для импорта")
    suffixes = [PurePosixPath(name).suffix.lower() for name, _ in files]
    if len(files) == 1 and suffixes[0] in {".xlsx", ".zip"}:
        name, source = files[0]
        source.seek(0)
        visits = read_xlsx(source, name=name) if suffixes[0] == ".xlsx" else _read_xls_archive(source, name)
    elif all(suffix == ".xls" for suffix in suffixes):
        visits = []
        for name, source in files:
            source.seek(0)
            visits.append(read_xls(source, name=name))
    else:
        raise ValueError("Выберите один XLSX, один ZIP с карточками или несколько файлов XLS")
    if not visits:
        raise ValueError("В выбранном файле нет карточек визитов")
    return visits


def main():
    from ilfa.storage import DB_PATH, import_visits
    parser = argparse.ArgumentParser(description="Импорт карточек визитов в DuckDB")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--xlsx", type=Path, help="Начальная сводная таблица")
    source.add_argument("--xls", nargs="+", type=Path, help="Карточки .xls или папки с выгрузкой")
    args = parser.parse_args()
    try:
        visits = read_xlsx(args.xlsx) if args.xlsx else read_xls_batch(args.xls)
        if not visits:
            parser.error("Нет карточек для импорта")
        added, skipped = import_visits(args.db, visits)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Добавлено визитов: {added}. Уже были в базе: {skipped}.")


if __name__ == "__main__":
    main()
