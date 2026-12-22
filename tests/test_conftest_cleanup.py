"""The session cleanup removes only the session's own tree (SabioAstra, #147 finding 7)."""
import stat

from tests import conftest


def test_cleanup_removes_only_the_sessions_own_tree(tmp_path):
    own = tmp_path / 'own'
    sealed = own / 'runtime' / 'v1'
    sealed.mkdir(parents=True)
    (sealed / 'file').write_text('x')
    for path in (sealed / 'file', sealed):
        path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    keep = tmp_path / 'garbage-fixture' / 'keep'
    keep.mkdir(parents=True)
    other = tmp_path / 'pytest-7'
    other.mkdir()
    conftest.cleanup_session_tree(own)
    assert not own.exists() and keep.is_dir() and other.is_dir()
