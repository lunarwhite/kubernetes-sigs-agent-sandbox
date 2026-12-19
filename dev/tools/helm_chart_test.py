# Copyright 2026 The Kubernetes Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for resources rendered by the Helm charts."""

import difflib
import importlib.util
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

import yaml

from shared import utils

REPO_ROOT = Path(utils.get_repo_root())


# The release tool is an extensionless script, so load it as release_test.py does.
_loader = SourceFileLoader("release", str(Path(__file__).with_name("release")))
release = importlib.util.module_from_spec(
    importlib.util.spec_from_loader("release", _loader)
)
_loader.exec_module(release)

# The files the release assets contain, minus the CRDs: helm template skips them,
# and codegen writes both copies. As in the assets, the core install is the files
# without "extensions" in their names.
_K8S_MANIFESTS = sorted(
    str(Path(path).relative_to(REPO_ROOT))
    for path in release._glob_release_yamls(str(REPO_ROOT / "k8s"))
    if Path(path).parent.name != "crds"
)
CONTROLLER_CORE_MANIFESTS = [
    path for path in _K8S_MANIFESTS if "extensions" not in Path(path).name
]
CONTROLLER_EXTENSIONS_MANIFESTS = CONTROLLER_CORE_MANIFESTS + [
    path for path in _K8S_MANIFESTS if "extensions" in Path(path).name
]
ROUTER_MANIFESTS = [
    f"sandbox-router/deploy/{path}"
    for path in yaml.safe_load(
        (REPO_ROOT / "sandbox-router/deploy/kustomization.yaml").read_text()
    )["resources"]
]
# Router files that the kustomization leaves out, each with the chart values
# that render the same objects.
ROUTER_OPTIONAL_MANIFESTS = {
    "sandbox-router/deploy/rbac-tokenreview.yaml": ["authz.mode=tokenreview"],
}

# The charts add Helm release labels and select Pods by app.kubernetes.io labels,
# while the controller's static manifests keep their immutable app selector. Pod
# templates still compare app, which both copies set.
IDENTITY_LABELS = {
    "app",
    "app.kubernetes.io/instance",
    "app.kubernetes.io/managed-by",
    "app.kubernetes.io/name",
    "app.kubernetes.io/version",
    "helm.sh/chart",
}
FIX_HINT = (
    "Change one copy to match the other, or handle the difference in _normalize "
    "if it is deliberate."
)


def _by_key(text):
    return {
        (
            document["kind"],
            document["metadata"].get("namespace", ""),
            document["metadata"]["name"],
        ): document
        for document in yaml.safe_load_all(text)
        if document
    }


def _normalize_args(args):
    normalized = []
    for arg in args:
        if arg == "--extensions":
            arg = "--extensions=true"
        # Both flags default to these values, and only the charts spell them out.
        if arg in ("--extensions=false", "--authz-mode=allow-all"):
            continue
        normalized.append(arg)
    return normalized


def _normalize(obj):
    """Drops the labels, selectors, and image fields that differ by design."""
    spec = obj.get("spec", {})
    template = spec.get("template", {})
    for meta, ignored in (
        (obj["metadata"], IDENTITY_LABELS),
        (template.get("metadata", {}), IDENTITY_LABELS - {"app"}),
    ):
        labels = {
            key: value
            for key, value in meta.pop("labels", {}).items()
            if key not in ignored
        }
        if labels:
            meta["labels"] = labels
    if obj["kind"] in ("Deployment", "Service"):
        spec.pop("selector", None)
    pod = template.get("spec", {})
    for constraint in pod.get("topologySpreadConstraints", []):
        constraint.pop("labelSelector", None)
    for container in pod.get("containers", []):
        container.pop("image", None)
        container.pop("imagePullPolicy", None)
        container["args"] = _normalize_args(container.get("args", []))
    return obj


def _dump(obj):
    return yaml.safe_dump(_normalize(obj)).splitlines()


class HelmChartTest(unittest.TestCase):
    @staticmethod
    def _helm_binary():
        return subprocess.run(
            utils.go_tool_args("-n", "helm"),
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_deployment_labels_render_only_on_deployment_metadata(self):
        helm_binary = self._helm_binary()
        result = subprocess.run(
            [
                helm_binary,
                "template",
                "agent-sandbox",
                str(REPO_ROOT / "helm"),
                "--set",
                "image.tag=v0.0.0-test",
                "--set",
                "deploymentLabels.team=platform",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        documents = list(yaml.safe_load_all(result.stdout))
        deployment = next(
            document
            for document in documents
            if document and document["kind"] == "Deployment"
        )

        self.assertEqual(deployment["metadata"]["labels"]["team"], "platform")
        self.assertNotIn(
            "team", deployment["spec"]["template"]["metadata"]["labels"]
        )

    def test_source_chart_requires_image_tag(self):
        helm_binary = self._helm_binary()
        result = subprocess.run(
            [helm_binary, "template", "agent-sandbox", str(REPO_ROOT / "helm")],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image.tag is required", result.stderr)

    def test_packaged_chart_defaults_image_tag_to_app_version(self):
        helm_binary = self._helm_binary()
        with tempfile.TemporaryDirectory() as tmp_dir:
            subprocess.run(
                [
                    helm_binary,
                    "package",
                    str(REPO_ROOT / "helm"),
                    "--destination",
                    tmp_dir,
                    "--version",
                    "1.2.3",
                    "--app-version",
                    "v1.2.3",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            tgz = str(Path(tmp_dir) / "agent-sandbox-1.2.3.tgz")
            result = subprocess.run(
                [helm_binary, "template", "agent-sandbox", tgz],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )

        documents = list(yaml.safe_load_all(result.stdout))
        deployment = next(
            document
            for document in documents
            if document and document["kind"] == "Deployment"
        )
        self.assertEqual(
            deployment["metadata"]["labels"]["app.kubernetes.io/version"],
            "v1.2.3",
        )
        self.assertEqual(
            deployment["spec"]["template"]["spec"]["containers"][0]["image"],
            "registry.k8s.io/agent-sandbox/agent-sandbox-controller:v1.2.3",
        )

    def _render(self, chart, release, *values):
        args = [
            self._helm_binary(),
            "template",
            release,
            str(REPO_ROOT / chart),
            "--namespace",
            "agent-sandbox-system",
        ]
        for value in values:
            args += ["--set", value]
        result = subprocess.run(
            args, cwd=REPO_ROOT, capture_output=True, text=True, check=True
        )
        label = " ".join(["helm template", chart] + [f"--set {v}" for v in values])
        return label, _by_key(result.stdout)

    def _render_controller(self, *values):
        return self._render("helm", "agent-sandbox", "image.tag=v0", *values)

    def _render_router(self, *values):
        return self._render(
            "sandbox-router/helm", "sandbox-router", "image.tag=latest", *values
        )

    def _assert_matches_static(self, label, rendered, static_paths):
        # Later files override earlier ones, as the sequential kubectl apply does.
        static = {
            key: (path, obj)
            for path in static_paths
            for key, obj in _by_key((REPO_ROOT / path).read_text()).items()
        }
        unmatched = [f"- {label}: {key}" for key in sorted(rendered.keys() - static)]
        unmatched += [
            f"+ {static[key][0]}: {key}" for key in sorted(static.keys() - rendered)
        ]
        if unmatched:
            self.fail("\n".join(unmatched + [FIX_HINT]))
        for key, (path, obj) in static.items():
            diff = "\n".join(
                difflib.unified_diff(
                    _dump(rendered[key]), _dump(obj), label, path, lineterm=""
                )
            )
            with self.subTest(object=key):
                if diff:
                    self.fail(f"{diff}\n{FIX_HINT}")

    def test_controller_core_matches_static_manifests(self):
        label, rendered = self._render_controller()
        # The core static install deliberately omits the optional
        # agent-sandbox-config mount that the chart renders in both modes.
        deployment = rendered[
            ("Deployment", "agent-sandbox-system", "agent-sandbox-controller")
        ]
        pod = deployment["spec"]["template"]["spec"]
        pod.pop("volumes")
        pod["containers"][0].pop("volumeMounts")
        self._assert_matches_static(label, rendered, CONTROLLER_CORE_MANIFESTS)

    def test_controller_extensions_matches_static_manifests(self):
        self._assert_matches_static(
            *self._render_controller("controller.extensions=true"),
            CONTROLLER_EXTENSIONS_MANIFESTS,
        )

    def test_router_matches_static_manifests(self):
        self._assert_matches_static(*self._render_router(), ROUTER_MANIFESTS)

    def test_router_optional_manifests_match_chart_options(self):
        _, default = self._render_router()
        for path, values in ROUTER_OPTIONAL_MANIFESTS.items():
            with self.subTest(path=path):
                label, rendered = self._render_router(*values)
                added = {
                    key: obj for key, obj in rendered.items() if key not in default
                }
                self._assert_matches_static(label, added, [path])

    def test_router_static_manifests_are_all_compared(self):
        files = {
            str(path.relative_to(REPO_ROOT))
            for path in (REPO_ROOT / "sandbox-router/deploy").glob("*.yaml")
        }
        files.discard("sandbox-router/deploy/kustomization.yaml")
        self.assertEqual(files, set(ROUTER_MANIFESTS) | set(ROUTER_OPTIONAL_MANIFESTS))


if __name__ == "__main__":
    unittest.main()
