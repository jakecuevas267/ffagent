import io

import pytest

from ffagent import bundle


class FakeS3:
    def __init__(self, objects: dict[str, bytes], page: int = 2):
        self.objects, self.page, self.calls = objects, page, []

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        self.calls.append(("list", Bucket, Prefix, ContinuationToken))
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        chunk = keys[start:start + self.page]
        more = start + self.page < len(keys)
        return {"Contents": [{"Key": k} for k in chunk], "IsTruncated": more,
                **({"NextContinuationToken": str(start + self.page)} if more else {})}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}


def test_sync_writes_config_and_playbooks_only(tmp_path):
    s3 = FakeS3({
        "ffagent/ffagent.yaml": b"season: 2026\n",
        "ffagent/playbook/waivers.md": b"- rule\n",
        "ffagent/playbook/lineup.example.md": b"# t\n",
        "ffagent/playbook/../evil.sh": b"rm -rf /\n",
        "ffagent/notes.txt": b"no\n",
        "ffagent/playbook/sub/deep.md": b"no\n",
        "other/ffagent.yaml": b"wrong prefix\n",
    })
    got = bundle.sync("s3://bkt/ffagent", tmp_path, client=s3)
    assert sorted(got) == ["ffagent.yaml", "playbook/lineup.example.md", "playbook/waivers.md"]
    assert (tmp_path / "ffagent.yaml").read_text() == "season: 2026\n"
    assert (tmp_path / "playbook" / "waivers.md").read_text() == "- rule\n"
    assert not (tmp_path / "notes.txt").exists() and not (tmp_path / "evil.sh").exists()
    assert len([c for c in s3.calls if c[0] == "list"]) == 3  # paginated: 6 keys under the prefix, 2 per page
    assert s3.calls[0][2] == "ffagent/"


def test_sync_without_prefix_and_bad_uris(tmp_path):
    s3 = FakeS3({"ffagent.yaml": b"x", "playbook/trades.md": b"y"}, page=10)
    assert sorted(bundle.sync("s3://bkt", tmp_path, client=s3)) == ["ffagent.yaml", "playbook/trades.md"]
    with pytest.raises(ValueError):
        bundle.parse_s3("https://bkt/ffagent")
    with pytest.raises(ValueError):
        bundle.parse_s3("s3://")
    assert bundle.parse_s3("s3://bkt/a/b/") == ("bkt", "a/b")


def test_sync_from_env_is_a_no_op_when_unset(monkeypatch, tmp_path):
    monkeypatch.delenv(bundle.ENV, raising=False)
    assert bundle.sync_from_env(tmp_path) is None
