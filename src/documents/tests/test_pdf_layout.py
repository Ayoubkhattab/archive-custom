import pikepdf

from documents import pdf_layout


def make_pdf(path, pages=40):
    with pikepdf.new() as pdf:
        for _ in range(pages):
            pdf.add_blank_page()
        pdf.save(path, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    return path


def test_page_index_is_grouped(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_layout, "MIN_SIZE", 0)
    path = make_pdf(tmp_path / "a.pdf")
    assert b"/ObjStm" not in path.read_bytes()
    assert pdf_layout.group_page_index(path)
    assert b"/ObjStm" in path.read_bytes()
    with pikepdf.open(path) as pdf:
        assert len(pdf.pages) == 40
    assert list(tmp_path.iterdir()) == [path]


def test_left_alone(tmp_path):
    small = make_pdf(tmp_path / "small.pdf")
    before = small.read_bytes()
    assert not pdf_layout.group_page_index(small)
    assert small.read_bytes() == before


def test_unreadable_file_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_layout, "MIN_SIZE", 0)
    path = tmp_path / "bad.pdf"
    path.write_text("not a pdf")
    assert not pdf_layout.group_page_index(path)
    assert path.read_text() == "not a pdf"
