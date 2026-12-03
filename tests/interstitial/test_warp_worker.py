"""Workers must leave immutable ontology releases unchanged."""
import pytest

from apps.interstitial.engine.warp_worker import WorkerClient


@pytest.mark.parametrize("persistent", [True, False])
def test_worker_does_not_write_into_snapshot(tmp_path, persistent):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")
    (scripts / "check_fixture.py").write_text(
        "import helper\ndef main(argv):\n    print(helper.VALUE)\n    return 0\n"
        "if __name__ == '__main__':\n    main([])\n", encoding="utf-8")
    before = {p.relative_to(tmp_path) for p in tmp_path.rglob('*')}
    with WorkerClient(tmp_path, persistent=persistent) as worker:
        result = worker.run("check_fixture", [])
    assert result.ok and "42" in result.stdout
    assert {p.relative_to(tmp_path) for p in tmp_path.rglob('*')} == before
