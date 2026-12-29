"""The Quadlet units name only what exists, and give each job only what is its own."""

import re
import tomllib
from pathlib import Path

import pytest

from muninn.config import SECTIONS, load_config
from muninn.config.status import JOBS

ROOT = Path(__file__).parent.parent
UNITS = ROOT / "deploy" / "quadlet"
# The secrets of each job, as in the config code.
SECRETS = {
    "sync": SECTIONS["sync"].secrets,
    "import": SECTIONS["import"].secrets,
    "git": SECTIONS["git"].secrets,
}


def lines(path: Path, *, commented: bool = True) -> list[tuple[str, str]]:
    """The `key=value` lines of a unit or env file, with `commented` the disabled ones too."""
    prefix = r"(?:# )?" if commented else ""
    found = re.findall(rf"^{prefix}([A-Za-z_]+)=(.*)$", path.read_text(), re.MULTILINE)
    return [(key, value.strip()) for key, value in found]


def values(path: Path, key: str, **options: bool) -> list[str]:
    return [value for name, value in lines(path, **options) if name == key]


def container(job: str) -> Path:
    return UNITS / f"muninn-{job}.container"


def test_one_container_and_env_example_per_job() -> None:
    assert sorted(p.name for p in UNITS.glob("*.container")) == sorted(
        f"muninn-{job}.container" for job in JOBS
    )
    assert sorted(p.name for p in UNITS.glob("*.env.example")) == sorted(
        f"{job}.env.example" for job in JOBS
    )


@pytest.mark.parametrize("job", JOBS)
def test_command_health_and_updates(job: str) -> None:
    unit = dict(lines(container(job), commented=False))
    assert unit["Exec"] == f"{job} run"
    assert unit["HealthCmd"] == f"muninn health {job}"
    assert unit["Notify"] == "healthy"
    assert unit["AutoUpdate"] == "registry"
    assert unit["Pod"] == "muninn.pod"


def test_all_images_have_the_same_major_tag() -> None:
    images = {value for job in JOBS for value in values(container(job), "Image")}
    assert images == {"ghcr.io/emrys-merlin/muninn:0"}


@pytest.mark.parametrize("job", JOBS)
def test_variables_exist_and_secrets_are_the_jobs_own(job: str) -> None:
    own = {f"{name}_FILE" for name in SECRETS[job]}
    variables = [value.split("=", 1) for value in values(container(job), "Environment")]
    variables += [list(line) for line in lines(UNITS / f"{job}.env.example") if line[0].isupper()]
    reference = (ROOT / "docs" / "reference" / "configuration.md").read_text()
    mounts = {secret.split(",")[0] for secret in values(container(job), "Secret")}
    for name, value in variables:
        assert name == "MUNINN_CONFIG" or name in own
        assert name.removesuffix("_FILE") in reference
        if name != "MUNINN_CONFIG":
            assert value.removeprefix("/run/secrets/") in mounts
    assert len(mounts) == len(own)


@pytest.mark.parametrize("job", JOBS)
def test_volumes(job: str) -> None:
    volumes = dict(v.split(":", 1)[::-1] for v in values(container(job), "Volume"))
    assert volumes == {
        "/config:ro,z": "%h/.config/muninn",
        "/vault:z": "muninn-vault.volume",
        "/status:z": "muninn-status.volume",
        "/state:Z": f"muninn-{job}-state.volume",
    }
    for source in volumes.values():
        if source.endswith(".volume"):
            assert values(UNITS / source, "VolumeName") == [source.removesuffix(".volume")]


def test_container_paths_are_the_defaults(tmp_path: Path) -> None:
    empty = tmp_path / "config.toml"
    empty.write_text("")
    config = load_config({"MUNINN_CONFIG": str(empty)})
    assert [str(config.vault.path), str(config.status.folder), str(config.state.folder)] == [
        "/vault",
        "/status",
        "/state",
    ]


def test_ports_and_publishing() -> None:
    example = tomllib.loads((ROOT / "config.example.toml").read_text())
    ports = {example["status"][f"{job}_port"] for job in JOBS}
    pod = UNITS / "muninn.pod"
    assert not values(pod, "PublishPort", commented=False)
    (published,) = values(pod, "PublishPort")
    address, host_port, port = published.split(":")
    assert address == "127.0.0.1"
    assert host_port == port
    assert int(port) in ports


def test_everything_is_in_the_reference() -> None:
    reference = (ROOT / "docs" / "reference" / "deployment.md").read_text()
    for path in UNITS.iterdir():
        if path.suffix in (".pod", ".container", ".volume"):
            assert f"`{path.name}`" in reference
        for key, value in lines(path):
            if key in ("VolumeName", "ContainerName"):
                assert f"`{value}`" in reference
            if key == "Secret":
                assert f"`{value.split(',')[0]}`" in reference
            if key == "Environment":
                assert f"`{value.split('=')[0]}`" in reference
