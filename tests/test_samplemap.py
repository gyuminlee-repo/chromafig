import unittest

from chromafig.samplemap import (
    EXPORT_COLUMNS,
    MapError,
    export_csv,
    guess_mapping,
    plan,
    read_table,
)

IDS = ["001-P1-A1-S1.D", "002-P1-A2-S2.D", "007-P1-B1-R1.D"]
VIALS = {
    "001-P1-A1-S1.D": "P1-A1",
    "002-P1-A2-S2.D": "P1-A2",
    "007-P1-B1-R1.D": "P1-B1",
}

SYNTHETIC_MAP = (
    "\ufeffseq,sample_id,kind,phase,trp_mM,rep,std_uM,label\n"
    "001,S1,standard,,,,1,Std 1\n"
    "002,S2,standard,,,,3,Std 3\n"
    "007,R1,culture,mid-exponential,0.0,1,,Culture A r1\n"
)


class ExportCsv(unittest.TestCase):
    def test_export_reads_back_with_every_column_guessed(self) -> None:
        text = export_csv(
            [
                {
                    "seq": 1,
                    "injection_id": IDS[0],
                    "vial": "P1-A1",
                    "sample_name": "Trp 0, A",
                    "condition": "Trp 0",
                    "role": "standard",
                    "concentration": 2.5,
                    "include": False,
                }
            ]
        )
        self.assertTrue(text.startswith("\ufeff"))
        columns, rows = read_table(text)
        self.assertEqual(columns, list(EXPORT_COLUMNS))
        self.assertEqual(rows[0]["sample_name"], "Trp 0, A")
        self.assertEqual(
            (rows[0]["concentration"], rows[0]["include"]), ("2.5", "false")
        )
        self.assertEqual(
            guess_mapping(columns),
            {
                "key": "injection_id",
                "sample_name": ["sample_name"],
                "condition": ["condition"],
                "role": "role",
                "concentration": "concentration",
                "include": "include",
            },
        )


class ReadTable(unittest.TestCase):
    def test_bom_header_and_blank_rows(self) -> None:
        columns, rows = read_table(SYNTHETIC_MAP + ",,,,,,,\n")
        self.assertEqual(columns[0], "seq")
        self.assertEqual(len(rows), 3)

    def test_semicolon_and_tab_delimiters(self) -> None:
        for text in ("seq;label\n1;a, b\n", "seq\tlabel\n1\ta, b\n"):
            with self.subTest(text=text):
                columns, rows = read_table(text)
                self.assertEqual(columns, ["seq", "label"])
                self.assertEqual(rows, [{"seq": "1", "label": "a, b"}])

    def test_rejects_bad_tables(self) -> None:
        for text, needle in (
            ("seq,label\n1,\ufffd\ufffd\n", "CSV UTF-8"),
            ("", "no header row"),
            ("a,b\n", "no data rows"),
            ("a,a\n1,2\n", "repeated"),
            ("a,\n1,2\n", "needs a name"),
            ("a,b\n1,2,3\n", "more cells"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(MapError, needle):
                read_table(text)


class Plan(unittest.TestCase):
    def setUp(self) -> None:
        self.columns, self.rows = read_table(SYNTHETIC_MAP)

    def test_guess_for_the_synthetic_map(self) -> None:
        guess = guess_mapping(self.columns)
        self.assertEqual(guess["key"], "seq")
        self.assertEqual(guess["sample_name"], ["label"])
        self.assertEqual(guess["role"], "kind")
        self.assertEqual(guess["concentration"], "std_uM")
        self.assertEqual(guess["condition"], [])
        self.assertIsNone(guess_mapping(["seq", "std_dev"])["concentration"])

    def test_synthetic_map_by_sequence_number(self) -> None:
        mapping = guess_mapping(self.columns) | {"condition": ["phase", "trp_mM"]}
        updates, report = plan(self.columns, self.rows, mapping, IDS, VIALS)
        # 표준은 phase 와 trp_mM 이 비어 있어 낡은 조건이 남지 않고 비워진다.
        self.assertEqual(
            updates["001-P1-A1-S1.D"],
            {
                "sample_name": "Std 1",
                "condition": "",
                "role": "standard",
                "concentration": 1.0,
            },
        )
        # "culture" is not a role: the injection keeps its current role instead of becoming
        # a sample that would silently enter the condition statistics.
        self.assertEqual(
            updates["007-P1-B1-R1.D"],
            {
                "sample_name": "Culture A r1",
                "condition": "mid-exponential 0.0",
                "concentration": None,
            },
        )
        self.assertEqual(report["matched"], 3)
        self.assertEqual(report["unknown_roles"], ["culture"])
        self.assertEqual(report["unmatched_rows"], [])
        self.assertEqual(
            report["fields"], ["sample_name", "condition", "role", "concentration"]
        )
        self.assertEqual(
            report["row_targets"][2],
            {
                "row": 4,
                "key": "007",
                "injection_id": "007-P1-B1-R1.D",
                "unknown_role": "culture",
            },
        )

    def test_key_by_name_vial_and_unmatched(self) -> None:
        columns, rows = read_table("id,name\n002-P1-A2-S2,two\nP1-B1,seven\n099,none\n")
        updates, report = plan(
            columns, rows, {"key": "id", "sample_name": ["name"]}, IDS, VIALS
        )
        self.assertEqual(set(updates), {"002-P1-A2-S2.D", "007-P1-B1-R1.D"})
        self.assertEqual(report["unmatched_rows"], ["099"])
        self.assertEqual(report["not_in_file"], ["001-P1-A1-S1.D"])
        # The preview lists the unmatched row in file order with no injection.
        self.assertEqual(
            [(t["row"], t["key"], t["injection_id"]) for t in report["row_targets"]],
            [
                (2, "002-P1-A2-S2", "002-P1-A2-S2.D"),
                (3, "P1-B1", "007-P1-B1-R1.D"),
                (4, "099", None),
            ],
        )

    def test_key_by_original_sample_name(self) -> None:
        names = {
            "001-P1-A1-S1.D": "S1",
            "002-P1-A2-S2.D": "#12",
            "007-P1-B1-R1.D": "Blank",
        }
        columns, rows = read_table("sample_name,label\ns1,one\n#12,twelve\nBLANK,b\n")
        guess = guess_mapping(columns)
        self.assertEqual(guess["key"], "sample_name")
        self.assertEqual(guess["sample_name"], ["label"])
        updates, report = plan(columns, rows, guess, IDS, VIALS, names)
        self.assertEqual(
            {i: u["sample_name"] for i, u in updates.items()},
            {
                "001-P1-A1-S1.D": "one",
                "002-P1-A2-S2.D": "twelve",
                "007-P1-B1-R1.D": "b",
            },
        )
        self.assertEqual(report["unmatched_rows"], [])
        # Without the sequence names nothing matches.
        with self.assertRaisesRegex(MapError, "No row"):
            plan(columns, rows, guess, IDS, VIALS)

    def test_sample_name_is_the_last_match_target(self) -> None:
        # A vial that is also another injection's sample name goes to the vial.
        names = {i: "" for i in IDS} | {"007-P1-B1-R1.D": "P1-A1"}
        columns, rows = read_table("name,label\nP1-A1,x\n")
        updates, _ = plan(columns, rows, guess_mapping(columns), IDS, VIALS, names)
        self.assertEqual(set(updates), {"001-P1-A1-S1.D"})
        self.assertEqual(guess_mapping(columns)["key"], "name")

    def test_ambiguous_sample_name_is_refused(self) -> None:
        names = {"001-P1-A1-S1.D": "Blank", "002-P1-A2-S2.D": "blank"}
        columns, rows = read_table("name,label\nBlank,b\n")
        with self.assertRaisesRegex(MapError, "matches 2 injections"):
            plan(
                columns,
                rows,
                {"key": "name", "sample_name": ["label"]},
                IDS,
                VIALS,
                names,
            )

    def test_unicode_digits_and_negative_zero(self) -> None:
        columns, rows = read_table("seq,n,c\n\u00b2,x,1\n1,a,-0\n")
        updates, report = plan(
            columns,
            rows,
            {"key": "seq", "sample_name": ["n"], "concentration": "c"},
            IDS,
            VIALS,
        )
        self.assertEqual(report["unmatched_rows"], ["\u00b2"])
        self.assertEqual(str(updates["001-P1-A1-S1.D"]["concentration"]), "0.0")

    def test_problem_rows_raise(self) -> None:
        for text, mapping, needle in (
            ("seq,c\n1,abc\n", {"key": "seq", "concentration": "c"}, "not a number"),
            ("seq,c\n1,-2\n", {"key": "seq", "concentration": "c"}, "0 or more"),
            ("seq,i\n1,maybe\n", {"key": "seq", "include": "i"}, "yes/no"),
            ("seq,n\n1,a\n001,b\n", {"key": "seq", "sample_name": ["n"]}, "both point"),
            ("seq,n\n,a\n", {"key": "seq", "sample_name": ["n"]}, "cell is empty"),
            ("seq,n\n1,a\n", {"key": "nope", "sample_name": ["n"]}, "key"),
            ("seq,n\n1,a\n", {"key": "seq", "sample_name": ["x"]}, "Not a column"),
            ("seq,n\n1,a\n", {"key": "seq"}, "at least one column"),
            ("seq,n\n99,a\n", {"key": "seq", "sample_name": ["n"]}, "No row"),
            ("seq,n\n1,a\n", {"key": "seq", "sample_name": 5}, "list of column"),
            ("seq,n\n1,a\n", {"key": "seq", "role": ["n"]}, "one column"),
        ):
            columns, rows = read_table(text)
            with self.subTest(needle=needle), self.assertRaisesRegex(MapError, needle):
                plan(columns, rows, mapping, IDS, VIALS)

    def test_empty_cells_clear_text_but_keep_role_and_include(self) -> None:
        columns, rows = read_table("seq,n,c,r,i\n1,,,,\n2,b,5,blank,no\n")
        mapping = {
            "key": "seq",
            "sample_name": ["n"],
            "concentration": "c",
            "role": "r",
            "include": "i",
        }
        updates, _ = plan(columns, rows, mapping, IDS, VIALS)
        self.assertEqual(
            updates["001-P1-A1-S1.D"], {"sample_name": "", "concentration": None}
        )
        self.assertEqual(
            updates["002-P1-A2-S2.D"],
            {
                "sample_name": "b",
                "concentration": 5.0,
                "role": "blank",
                "include": False,
            },
        )


if __name__ == "__main__":
    unittest.main()
