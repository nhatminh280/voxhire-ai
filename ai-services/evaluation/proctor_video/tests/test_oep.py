"""OEP loader: gt.txt parsing (CRLF, MMSS), subject groups, which webcam file is complete. Synthetic folders only."""
import zipfile

from evaluation.proctor_video import oep


def test_parse_gt_mmss_crlf_and_bad_lines():
    text = "0135\t0204\t1\r\n0205\t0220\t1\r\n\r\n0930 1013 3\r\nabc def 2\r\n0300 0250 2\r\n12\r\n"
    intervals, bad = oep.parse_gt(text)
    assert intervals == [(95.0, 124.0, "1"), (125.0, 140.0, "1"), (570.0, 613.0, "3")]
    assert bad == 3  # words, an end before its start, a line with one field; blank lines are not counted


def test_seconds_above_59_are_a_bad_line():
    intervals, bad = oep.parse_gt("0160 0200 1\n0100 0160 2\n0100 0130 3\n")
    assert intervals == [(60.0, 90.0, "3")] and bad == 2


def test_parse_gt_without_trailing_newline_and_extra_spaces():
    assert oep.parse_gt("0001  0003   6")[0] == [(1.0, 3.0, "6")]


def test_groups_follow_the_readme():
    for n in (1, 2, 9, 17, 20, 24):
        assert oep.group_of(n) == "actor"
    for n in (10, 11, 16, 18, 19):
        assert oep.group_of(n) == "real"
    assert oep.subject_number("subject17") == 17
    assert len(oep.ACTORS) == 15 and len(oep.REAL) == 9


def write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def listing(root, rows):
    (root / "files.txt").write_text("".join(f"OEP database/{p}   {s}  2024-01-16 12:34:52.770000  \n" for p, s in rows))


def test_plain_avi_is_complete_only_at_the_listed_size(tmp_path):
    listing(tmp_path, [("subject1/Yousef1.avi", 10), ("subject1/Yousef2.avi", 20)])
    write(tmp_path / "subject1" / "Yousef1.avi", 7)
    write(tmp_path / "subject1" / "Yousef2.avi", 20)  # the wearcam is never used
    w = oep.find_webcam(tmp_path / "subject1", oep.expected_sizes(tmp_path))
    assert w.kind == "avi" and not w.complete and w.path.name == "Yousef1.avi"
    write(tmp_path / "subject1" / "Yousef1.avi", 10)
    w = oep.find_webcam(tmp_path / "subject1", oep.expected_sizes(tmp_path))
    assert w.complete and w.path.name == "Yousef1.avi"


def test_wearcam_only_is_not_a_webcam(tmp_path):
    write(tmp_path / "subject2" / "Jourabloo2.avi", 5)
    assert oep.find_webcam(tmp_path / "subject2", {}) is None


def test_zipped_webcam_in_the_nested_layout(tmp_path):
    d = tmp_path / "subject10" / "OEP database" / "subject10"
    d.mkdir(parents=True)
    with zipfile.ZipFile(d / "huangpi21.avi.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("huangpi21.avi", b"y" * 100)
    listing(tmp_path, [("subject10/huangpi21.avi", 100)])
    w = oep.find_webcam(tmp_path / "subject10", oep.expected_sizes(tmp_path))
    assert w.kind == "zip" and w.complete
    with oep.open_webcam(w, tmp_path / "scratch") as p:
        assert p.read_bytes() == b"y" * 100
        kept = p
    assert not kept.exists()  # the unzipped copy is removed again
    listing(tmp_path, [("subject10/huangpi21.avi", 999)])
    assert not oep.find_webcam(tmp_path / "subject10", oep.expected_sizes(tmp_path)).complete


def test_truncated_zip_is_not_complete(tmp_path):
    d = tmp_path / "subject10"
    d.mkdir()
    (d / "huangpi21.avi.zip").write_bytes(b"PK\x03\x04 not a full archive")
    w = oep.find_webcam(d, {})
    assert w is not None and not w.complete


def test_labels_file_for_own_clips(tmp_path):
    f = tmp_path / "labels.txt"
    f.write_text("# my clip\n0:10 0:25 phone\n30 41.5 look_away\n\n1:05:00 1:05:10 book\n")
    assert oep.load_labels(f) == [(10.0, 25.0, "phone"), (30.0, 41.5, "look_away"), (3900.0, 3910.0, "book")]


def test_plain_avi_is_preferred_over_a_leftover_zip(tmp_path):
    write(tmp_path / "subject10" / "huangpi21.avi", 100)
    d = tmp_path / "subject10" / "OEP database" / "subject10"
    d.mkdir(parents=True)
    with zipfile.ZipFile(d / "huangpi21.avi.zip", "w") as z:
        z.writestr("huangpi21.avi", b"y" * 100)
    assert oep.find_webcam(tmp_path / "subject10", {}).kind == "avi"
