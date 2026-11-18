"""Regression tests for the read-only VBCCPAS problem checker.

All database checks use disposable SQLite fixtures. The repository's society.db
is deliberately never opened by CI tests.
"""
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "problem_checker.py"


def make_database(path: Path, *, orphaned_borrowing: bool = False) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE Users (
                UserID INTEGER PRIMARY KEY, Username TEXT, Password TEXT, Role TEXT
            );
            CREATE TABLE Members (
                MemberID INTEGER PRIMARY KEY, Name TEXT, Class TEXT, Roll TEXT, Email TEXT
            );
            CREATE TABLE Events (
                EventID INTEGER PRIMARY KEY, Title TEXT, Date TEXT, Location TEXT, Notes TEXT
            );
            CREATE TABLE Inventory (
                ItemID INTEGER PRIMARY KEY, Name TEXT, Quantity INTEGER, Notes TEXT
            );
            CREATE TABLE BorrowedItems (
                BorrowID INTEGER PRIMARY KEY, ItemID INTEGER, MemberID INTEGER,
                BorrowDate TEXT, ReturnDate TEXT, Returned BOOLEAN
            );
            CREATE TABLE Attendance (
                AttID INTEGER PRIMARY KEY, MemberID INTEGER, EventID INTEGER,
                Present BOOLEAN, Timestamp TEXT
            );
            INSERT INTO Members VALUES (1, 'Fixture Member', '12A', '001', NULL);
            INSERT INTO Events VALUES (1, 'Fixture Event', '2099-01-01', NULL, NULL);
            INSERT INTO Inventory VALUES (1, 'Fixture Camera', 1, NULL);
        """)
        if orphaned_borrowing:
            conn.execute(
                "INSERT INTO BorrowedItems VALUES (1, 1, 999, '2099-01-01', NULL, 0)"
            )


class ProblemCheckerTests(unittest.TestCase):
    def run_checker(self, database: Path, *, strict: bool):
        command = [sys.executable, str(CHECKER), "--database", str(database)]
        if strict:
            command.append("--strict")
        return subprocess.run(
            command, cwd=ROOT, capture_output=True, text=True, timeout=30
        )

    def test_clean_disposable_database_passes_strict_check(self):
        with tempfile.TemporaryDirectory(prefix="vbccpas-checker-test-") as folder:
            database = Path(folder) / "clean.db"
            make_database(database)
            result = self.run_checker(database, strict=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("0 warning(s) | 0 problem(s)", result.stdout)

    def test_orphaned_borrowing_is_a_release_blocking_warning_in_strict_mode(self):
        with tempfile.TemporaryDirectory(prefix="vbccpas-checker-test-") as folder:
            database = Path(folder) / "orphan.db"
            make_database(database, orphaned_borrowing=True)
            result = self.run_checker(database, strict=True)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("1 borrowing record(s) reference missing members", result.stdout)
            self.assertIn("strict mode treats warnings as blocking", result.stdout)
            # The checker must not repair or otherwise alter the fixture.
            with sqlite3.connect(database) as conn:
                self.assertEqual(
                    conn.execute("SELECT MemberID FROM BorrowedItems").fetchone()[0],
                    999,
                )

    def test_orphan_warning_remains_non_destructive_in_normal_mode(self):
        with tempfile.TemporaryDirectory(prefix="vbccpas-checker-test-") as folder:
            database = Path(folder) / "orphan.db"
            make_database(database, orphaned_borrowing=True)
            result = self.run_checker(database, strict=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("1 warning(s)", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
