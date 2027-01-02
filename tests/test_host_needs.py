"""The needs of the host that image upload and the diagram reader have, and
the one message that names each unmet need with its fix."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from types import SimpleNamespace
from typing import get_args

import pytest

from katra import cargo_build, diagrams, host_needs, sandbox, sandbox_runner
from katra.cargo_build import NO_CARGO, BuildFault
from katra.host_needs import FIXES, Need, fix_list, shows_network_fault
from tests.test_settings_save import App
from webapp import main
from webapp.cell import DECODER_NOT_BUILT, MODEL_READS_NO_IMAGE, images_off

#: The output of a build or an install with no network, as rustup, cargo and
#: npm wrote it on a host whose proxy refused each connection.
NETWORK_OUTPUTS = {
    "rustup": (
        "info: syncing channel updates for 1.100.1-x86_64-unknown-linux-gnu\n"
        "error: could not download file from 'https://static.rust-lang.org/dist/"
        "channel-rust-1.100.1.toml.sha256': error sending request for url:"
        " tcp connect error: Connection refused (os error 111)\n"
    ),
    "cargo": (
        "    Updating crates.io index\n"
        "error: failed to get `image` as a dependency of package"
        " `katra-image-decoder v0.1.0`\n\nCaused by:\n  download of config.json"
        " failed\n\nCaused by:\n  [6] Couldn't resolve host name (Could not"
        " resolve host: index.crates.io)\n"
    ),
    "npm": (
        "npm ERR! code ECONNREFUSED\nnpm ERR! syscall connect\nnpm ERR! network"
        " request to https://registry.npmjs.org/mermaid failed\n"
    ),
}

#: The output of cargo where no C linker is on PATH, as this host wrote it.
NO_LINKER_OUTPUT = (
    "   Compiling proc-macro2 v1.0.107\n"
    "error: linker `cc` not found\n"
    "  |\n  = note: No such file or directory (os error 2)\n"
)


#: The need that a missing program on PATH leaves unmet.
_TOOL_NEEDS: dict[str, Need] = {"cc": "linker", "npm": "npm"}


@pytest.fixture(autouse=True)
def fresh_kernel_check():
    """The kernel check keeps its answer for the process; each test asks
    again."""
    check = host_needs.kernel_accepts_limits
    check.cache_clear()
    yield
    check.cache_clear()


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A host where the diagram reader and the Rust programs are missing, and
    a fake check of each need. ``host.unmet`` holds the needs that are not
    met; each other need is met."""

    fake = SimpleNamespace(unmet=set())
    monkeypatch.setattr(main, "DECODER", tmp_path / "decoder")
    monkeypatch.setattr(main, "RULE_ENGINE", tmp_path / "engine")
    monkeypatch.setattr(main, "reader_fault", lambda: "the reader is not installed")
    monkeypatch.setattr(
        main,
        "install_reader",
        lambda: NETWORK_OUTPUTS["npm"] if "network" in fake.unmet else "",
    )
    monkeypatch.setattr(
        main,
        "build_program",
        lambda *_: BuildFault(
            "cargo build failed",
            NETWORK_OUTPUTS["cargo"] if "network" in fake.unmet else NO_LINKER_OUTPUT,
        ),
    )
    monkeypatch.setattr(
        host_needs, "rustup_installed", lambda: "rustup" not in fake.unmet
    )
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, **_: None if _TOOL_NEEDS.get(name) in fake.unmet else name,
    )
    monkeypatch.setattr(
        host_needs, "node_meets_floor", lambda timeout: "node" not in fake.unmet
    )
    monkeypatch.setattr(
        host_needs, "kernel_accepts_limits", lambda parser: "kernel" not in fake.unmet
    )
    return fake


def _start_warning(caplog) -> str | None:
    """The warning of :func:`main.prepare_programs` that names the needs, or
    ``None`` where it logs none."""
    with caplog.at_level(logging.WARNING, logger="webapp"):
        main.prepare_programs()
    found = [r.getMessage() for r in caplog.records if "Do each fix" in r.getMessage()]
    assert len(found) <= 1
    return found[0] if found else None


class TestTheStartWarning:
    def test_two_unmet_needs_are_both_named_in_one_message(self, host, caplog):
        host.unmet = {"rustup", "linker"}
        warning = _start_warning(caplog)
        assert FIXES["rustup"] in warning
        assert FIXES["linker"] in warning

    @pytest.mark.parametrize("need", get_args(Need))
    def test_each_need_alone_is_named_with_its_fix(self, need, host, caplog):
        host.unmet = {need}
        warning = _start_warning(caplog)
        assert [name for name in get_args(Need) if FIXES[name] in warning] == [need]

    def test_all_needs_are_named_in_order_in_one_message(self, host, caplog):
        host.unmet = set(get_args(Need))
        assert _start_warning(caplog) == (
            "image upload, the diagram reader and analysis are off. "
            + fix_list(get_args(Need))
        )

    def test_a_host_that_meets_each_need_gets_no_message(self, host, caplog):
        host.unmet = set()
        assert _start_warning(caplog) is None

    def test_a_built_decoder_and_a_reading_reader_need_nothing(
        self, host, monkeypatch, caplog
    ):
        """The container image holds the programs and no cargo. The start logs
        only the line of the reader's limits."""
        host.unmet = {"rustup", "linker", "node", "network"}
        main.DECODER.touch()
        main.RULE_ENGINE.touch()
        monkeypatch.setattr(main, "build_program", lambda *_: NO_CARGO)
        monkeypatch.setattr(main, "reader_fault", lambda: None)
        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_programs()
        assert [record.getMessage() for record in caplog.records] == [
            host_needs.reader_status()
        ]

    def test_a_built_decoder_still_needs_the_kernel(self, host, caplog):
        host.unmet = {"rustup", "kernel"}
        main.DECODER.touch()
        assert main.prepare_image_decoder() == ("kernel",)


class TestThePages:
    def test_an_unbuilt_decoder_with_only_the_kernel_unmet_names_the_build(self):
        """The kernel is not a need of the build, so a decoder that is not
        built with only the kernel unmet names the fault of the build too."""
        off = images_off(needs=("kernel",), decoder_built=False, model_reads=True)
        assert off.reason == (
            f"Image upload is off. {fix_list(('kernel',))} {DECODER_NOT_BUILT}"
        )

    def test_the_build_needs_are_the_needs_of_an_unbuilt_decoder(self, monkeypatch):
        """``DECODER_BUILD_NEEDS`` holds each need that ``image_needs``
        checks for a decoder that is not built, beside the kernel."""
        monkeypatch.setattr(host_needs, "rustup_installed", lambda: False)
        monkeypatch.setattr(shutil, "which", lambda _: None)
        monkeypatch.setattr(host_needs, "shows_network_fault", lambda _: True)
        monkeypatch.setattr(host_needs, "kernel_accepts_limits", lambda _: True)
        unmet = host_needs.image_needs(decoder_built=False, build_output="")
        assert set(unmet) == host_needs.DECODER_BUILD_NEEDS

    def test_the_reason_names_each_unmet_need_and_the_model(self):
        off = images_off(
            needs=("rustup", "kernel"), decoder_built=False, model_reads=False
        )
        assert off.reason == (
            f"Image upload is off. {fix_list(('rustup', 'kernel'))}"
            f" {MODEL_READS_NO_IMAGE}"
        )

    def test_the_files_page_names_each_unmet_need(self, monkeypatch, tmp_path):
        needs: tuple[Need, ...] = ("rustup", "linker", "kernel")
        monkeypatch.setattr("webapp.cell.image_needs", lambda **_: needs)
        (tmp_path / "app").mkdir(mode=0o700)
        page = App(tmp_path / "app").client.get("/files").text
        [upload] = re.findall(r'id="image_upload"[^>]*>(.*?)</script>', page, re.DOTALL)
        assert json.loads(upload)["off"] == f"Image upload is off. {fix_list(needs)}"

    def test_no_fix_holds_a_path_of_the_host_or_a_variable(self):
        """A page shows each fix."""
        for fix in FIXES.values():
            assert not re.search(r"(?<![\w.:/])/(?:home|usr|tmp|etc)\b|\$\w", fix)


def test_each_need_has_a_fix():
    assert tuple(FIXES) == get_args(Need)


class TestTheChecks:
    @pytest.mark.parametrize("tool", sorted(NETWORK_OUTPUTS))
    def test_the_output_of_each_tool_with_no_network_shows_a_network_fault(self, tool):
        assert shows_network_fault(NETWORK_OUTPUTS[tool])

    def test_a_missing_linker_is_no_network_fault(self):
        assert not shows_network_fault(NO_LINKER_OUTPUT)

    @pytest.mark.parametrize(
        ("code", "accepts"),
        [(0, True), (1, True), (127, True), (sandbox.FAULT_EXIT, False)],
    )
    def test_only_the_fault_of_the_launcher_is_a_kernel_that_refuses_the_limits(
        self, code, accepts, monkeypatch
    ):
        monkeypatch.setattr(
            sandbox_runner,
            "run",
            lambda *a, **k: subprocess.CompletedProcess([], code, b"", b""),
        )
        assert host_needs.kernel_accepts_limits("diagram-reader") is accepts

    @pytest.mark.parametrize("parser", get_args(sandbox.Parser))
    def test_this_kernel_accepts_the_limits_of_each_parser(self, parser):
        assert host_needs.kernel_accepts_limits(parser)

    def test_a_fault_of_the_reader_s_limits_leaves_image_upload_on(self, monkeypatch):
        """The image decoder takes no Landlock rule set. So a rule set that
        does not go on is a need of the diagram reader alone, and each parser
        is checked one time under its own limits."""
        checked: list[sandbox.Parser] = []

        def run(parser, *args, **kwargs):
            checked.append(parser)
            code = sandbox.FAULT_EXIT if parser == "diagram-reader" else 0
            return subprocess.CompletedProcess([], code, b"", b"")

        monkeypatch.setattr(sandbox_runner, "run", run)

        for _ in range(2):
            assert host_needs.image_needs(decoder_built=True, build_output="") == ()
            assert "kernel" in host_needs.diagram_needs("")
            assert "does not run" in host_needs.reader_status()
        assert sorted(checked) == ["diagram-reader", "image-decoder"]

    @pytest.mark.parametrize(
        ("code", "meets"), [(0, True), (diagrams._BAD_OPTION, False)]
    )
    def test_a_node_that_refuses_the_permission_option_is_below_the_floor(
        self, code, meets, monkeypatch
    ):
        ran = []

        def node(argv, **kwargs):
            ran.append((argv, kwargs["timeout"], kwargs["env"]))
            return subprocess.CompletedProcess(argv, code)

        monkeypatch.setattr(shutil, "which", lambda name, **_: "/opt/node")
        monkeypatch.setattr(subprocess, "run", node)
        monkeypatch.setenv("PATH", "/opt")
        assert diagrams.node_meets_floor(5) is meets
        assert ran == [(["/opt/node", "--permission", "-e", ""], 5, {"PATH": "/opt"})]

    def test_the_check_and_the_reading_agree_on_a_node_below_the_floor(
        self, monkeypatch
    ):
        """Both read the refusal of ``--permission`` as a Node below
        ``NODE_FLOOR``."""
        refused = subprocess.CompletedProcess([], diagrams._BAD_OPTION, b"", b"")
        monkeypatch.setattr(shutil, "which", lambda name, **_: "/opt/node")
        monkeypatch.setattr(subprocess, "run", lambda argv, **_: refused)
        monkeypatch.setattr(sandbox_runner, "run", lambda *a, **k: refused)
        assert not diagrams.node_meets_floor(5)
        with pytest.raises(diagrams.DiagramReaderMissing, match="or newer"):
            diagrams.read_diagram("flowchart LR\n  a --> b\n")

    def test_no_node_is_below_the_floor(self, monkeypatch):
        monkeypatch.setattr(shutil, "which", lambda name, **_: None)
        assert not diagrams.node_meets_floor(5)

    def test_cargo_beside_rustup_is_rustup_s(self, monkeypatch, tmp_path):
        monkeypatch.setenv("CARGO_HOME", str(tmp_path))
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "cargo").touch()
        assert not cargo_build.rustup_installed()
        (tmp_path / "bin" / "rustup").touch()
        assert cargo_build.rustup_installed()

    def test_a_distribution_s_cargo_is_not_rustup_s(self, monkeypatch, tmp_path):
        monkeypatch.setenv("CARGO_HOME", str(tmp_path / "none"))
        (tmp_path / "cargo").touch()
        monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / "cargo"))
        assert not cargo_build.rustup_installed()

    def test_the_install_gives_the_output_of_the_failed_step(self, monkeypatch):
        def fail(argv, **kwargs):
            raise subprocess.CalledProcessError(
                1, argv, output=b"", stderr=NETWORK_OUTPUTS["npm"].encode()
            )

        monkeypatch.setattr(subprocess, "run", fail)
        assert diagrams.install_reader() == NETWORK_OUTPUTS["npm"]
