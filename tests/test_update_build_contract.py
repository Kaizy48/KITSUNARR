import os
import runpy
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class UpdateBuildIdentityContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Lee versión, Dockerfile real y workflow. No recibe ni devuelve datos, hace
    # I/O local de solo lectura y no ejecuta build ni GitHub Actions.
    # ------------------------------------------------------------
    def setUp(self):
        self.version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.dockerfile = (ROOT / "dockerfile").read_text(encoding="utf-8")
        self.workflow = (
            ROOT / ".github/workflows/docker-publish.yml"
        ).read_text(encoding="utf-8")

    # ------------------------------------------------------------
    # Comprueba que VERSION contiene una semver simple y que un build local sin
    # argumento deja que version.py lea el archivo. Simula un cambio de versión
    # con una copia temporal del módulo, sin modificar la instalación ni el repo.
    # ------------------------------------------------------------
    def test_manual_build_uses_version_file_without_override(self):
        self.assertRegex(self.version, r"^\d+\.\d+\.\d+$")
        self.assertIn("ARG KITSUNARR_APP_VERSION", self.dockerfile.splitlines())
        self.assertIn("ENV KITSUNARR_APP_VERSION=${KITSUNARR_APP_VERSION}", self.dockerfile.splitlines())

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            version_module = root / "core" / "app" / "version.py"
            version_module.parent.mkdir(parents=True)
            version_module.write_bytes((ROOT / "core/app/version.py").read_bytes())
            major, minor, patch_version = map(int, self.version.split("."))
            changed_version = f"{major}.{minor}.{patch_version + 1}"
            (root / "VERSION").write_text(changed_version + "\n", encoding="utf-8")

            with patch.dict(os.environ, {"KITSUNARR_APP_VERSION": ""}, clear=True):
                self.assertEqual(runpy.run_path(str(version_module))["APP_VERSION"], changed_version)
            with patch.dict(os.environ, {"KITSUNARR_APP_VERSION": self.version}, clear=True):
                self.assertEqual(runpy.run_path(str(version_module))["APP_VERSION"], self.version)

    # ------------------------------------------------------------
    # Comprueba que imagen y workflow incorporan versión, SHA y canal sin token
    # runtime, y que la action señala el dockerfile minúsculo existente.
    # ------------------------------------------------------------
    def test_workflow_embeds_build_identity_in_real_dockerfile(self):
        for name in (
            "KITSUNARR_APP_VERSION",
            "KITSUNARR_BUILD_SHA",
            "KITSUNARR_BUILD_CHANNEL",
        ):
            self.assertIn(f"ARG {name}", self.dockerfile)
            self.assertIn(f"ENV {name}", self.dockerfile)
            self.assertIn(f"{name}=", self.workflow)
        self.assertIn("KITSUNARR_BUILD_SHA=${{ github.sha }}", self.workflow)
        self.assertIn("file: ./dockerfile", self.workflow)
        self.assertNotIn("GITHUB_TOKEN=${{", self.workflow)

    # ------------------------------------------------------------
    # Confirma que los tags se identifican como main y que ramas conservan su
    # nombre mediante github.ref, requisito para separar avisos estable/develop.
    # ------------------------------------------------------------
    def test_tag_and_branch_channels_are_resolved_explicitly(self):
        self.assertIn('build_channel="${GITHUB_REF_NAME}"', self.workflow)
        self.assertIn('if [[ "${GITHUB_REF_TYPE}" == "tag" ]]', self.workflow)
        self.assertIn('build_channel="main"', self.workflow)

    # ------------------------------------------------------------
    # Ejecuta solo el bloque Bash de identidad en un checkout ficticio. Varia
    # rama/tag con un VERSION de prueba y verifica que una etiqueta incompatible
    # no genere identidad ni alcance los pasos de publicación.
    # ------------------------------------------------------------
    def test_workflow_uses_version_file_for_branches_and_requires_matching_tag(self):
        identity_step = self.workflow.split("id: build_identity", 1)[1].split("      - name:", 1)[0]
        script = textwrap.dedent(identity_step.split("run: |\n", 1)[1])
        version = "1.2.3"
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            (checkout / "VERSION").write_text(f"{version}\n", encoding="utf-8")
            output = checkout / "workflow-output"
            for ref_type, name in (("branch", "main"), ("branch", "develop"), ("tag", f"v{version}"), ("tag", "v1.2.4")):
                with self.subTest(ref=name):
                    output.unlink(missing_ok=True)
                    env = dict(os.environ, GITHUB_REF_TYPE=ref_type, GITHUB_REF_NAME=name, GITHUB_OUTPUT=str(output))
                    result = subprocess.run(["bash", "-ec", script], cwd=checkout, env=env, capture_output=True, text=True)
                    if name == "v1.2.4":
                        self.assertEqual(result.returncode, 1)
                        self.assertIn("El tag debe coincidir con VERSION", result.stderr)
                        self.assertFalse(output.exists())
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        channel = "main" if ref_type == "tag" else name
                        self.assertEqual(output.read_text(encoding="utf-8"), f"app_version={version}\nbuild_channel={channel}\n")


if __name__ == "__main__":
    unittest.main()
