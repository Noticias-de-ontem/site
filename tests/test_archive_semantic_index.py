from archive_semantic_index import MODEL_VERSION, model_status


def test_e5_status_requires_both_nonempty_model_files(tmp_path, monkeypatch):
    model_dir = tmp_path / "e5"
    monkeypatch.setenv("ARQUIVO_E5_DIR", str(model_dir))

    missing = model_status(tmp_path)
    assert missing == {
        "ready": False,
        "model_version": MODEL_VERSION,
        "files": {"model_O4.onnx": 0, "tokenizer.json": 0},
        "missing": ["model_O4.onnx", "tokenizer.json"],
    }

    onnx = model_dir / "onnx"
    onnx.mkdir(parents=True)
    (onnx / "model_O4.onnx").write_bytes(b"onnx")
    (onnx / "tokenizer.json").write_text("{}", encoding="utf-8")

    assert model_status(tmp_path) == {
        "ready": True,
        "model_version": MODEL_VERSION,
        "files": {"model_O4.onnx": 4, "tokenizer.json": 2},
        "missing": [],
    }

    (onnx / "tokenizer.json").write_bytes(b"")
    assert model_status(tmp_path)["ready"] is False
