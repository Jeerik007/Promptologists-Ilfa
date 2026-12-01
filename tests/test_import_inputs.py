import unittest
from io import BytesIO, StringIO
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import xlrd
from openpyxl import Workbook

from ilfa.importer import read_uploaded_visits, read_xls_batch
from ilfa.storage import import_visits, read_visits


def xls_card(number, *, with_services=True):
    """Make a small BIFF worksheet with the same layout as a visit export."""
    def record(code, body=b""):
        return pack("<HH", code, len(body)) + body

    rows = [("№", number), ("Дата визита", "10.01.2025"), ("Фамилия", "Тестова"),
            ("Имя", "Анна"), ("ID пациента", "007")]
    if with_services:
        rows.extend([("Наименование", "Сумма", "Количество"), ("Осмотр", 100, 2), ("Снимок", 250, 1)])
    cells = [record(0x0009, pack("<HH", 0, 0x0010)), record(0x0042, pack("<H", 1251))]
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            address = pack("<HH", row, column) + b"\x00" * 3
            if isinstance(value, str):
                text = value.encode("cp1251")
                cells.append(record(0x0004, address + bytes([len(text)]) + text))
            else:
                cells.append(record(0x0003, address + pack("<d", value)))
    return b"".join([*cells, record(0x000a)])


def summary_xlsx():
    workbook = Workbook()
    workbook.active.append(("№", "Дата визита", "Фамилия", "Имя", "ID пациента",
                            "Наименование", "Сумма", "Количество"))
    workbook.active.append((101, "10.01.2025", "Тестова", "Анна", "007", "Осмотр", 100, 2))
    workbook.active.append((101, "10.01.2025", "Тестова", "Анна", "007", "Снимок", 250, 1))
    workbook.active.append((102, "10.01.2025", "Тестова", "Анна", "007"))
    result = BytesIO()
    workbook.save(result)
    workbook.close()
    return result.getvalue()


def zip_cards(cards):
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        for name, card in cards:
            archive.writestr(name, card)
        archive.writestr("readme.txt", "Synthetic visits")
        archive.writestr("~$temporary.xls", "Temporary Excel file")
    return result.getvalue()


class ImportInputsTests(unittest.TestCase):
    def setUp(self):
        open_workbook = xlrd.open_workbook

        def open_quietly(*args, **kwargs):
            return open_workbook(*args, **kwargs, logfile=StringIO())

        self.enterContext(patch("ilfa.importer.xlrd.open_workbook", side_effect=open_quietly))

    def test_summary_uploads_archive_and_nested_folder_have_equal_visits(self):
        cards = [("Визит №101.xls", xls_card(101)), ("Визит №102.XLS", xls_card(102, with_services=False))]
        expected = read_uploaded_visits([("Итог.xlsx", BytesIO(summary_xlsx()))])
        self.assertEqual(len(expected), 2)
        self.assertEqual(len(expected[0].services), 2)
        self.assertEqual(expected[1].services, [])
        self.assertEqual(expected[1].patient_id, "007")
        self.assertEqual(read_uploaded_visits([(name, BytesIO(data)) for name, data in cards]), expected)
        nested_paths = [(f"Зима/Январь/{name}", data) for name, data in cards]
        self.assertEqual(read_uploaded_visits([("Приёмы.zip", BytesIO(zip_cards(nested_paths)))]), expected)
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            for name, data in nested_paths:
                file = folder / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)
            (folder / "~$temp.xls").write_bytes(b"not an xls")
            stored = folder / "test.duckdb"
            self.assertEqual(import_visits(stored, read_xls_batch([folder])), (2, 0))
            self.assertEqual(import_visits(stored, expected), (0, 2))
            self.assertEqual(read_visits(stored), expected)

    def test_invalid_upload_identifies_file_and_mixed_formats_are_rejected(self):
        valid = ("Визит №101.xls", BytesIO(xls_card(101)))
        with self.assertRaisesRegex(ValueError, "повреждённая.xls"):
            read_uploaded_visits([valid, ("повреждённая.xls", BytesIO(b"damaged"))])
        with self.assertRaisesRegex(ValueError, "Приёмы.zip/Зима/Визит №999.xls"):
            data = zip_cards([("Зима/Визит №999.xls", xls_card(101))])
            read_uploaded_visits([("Приёмы.zip", BytesIO(data))])
        with self.assertRaisesRegex(ValueError, "в архиве нет карточек XLS"):
            read_uploaded_visits([("Пустой.zip", BytesIO(zip_cards([])))])
        with self.assertRaisesRegex(ValueError, "один XLSX"):
            read_uploaded_visits([valid, ("Итог.xlsx", BytesIO(summary_xlsx()))])
