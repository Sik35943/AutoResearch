"""Bundle prebuilt assets in release wheels without making editable installs depend on Node."""

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WorkbenchAssets(BuildHookInterface):
    def initialize(self, version, build_data):
        if version == "editable":
            return
        assets = Path(self.root, "web", "dist")
        if not (assets / "index.html").is_file():
            raise FileNotFoundError("Build web/dist first: pnpm --dir web build")
        build_data["force_include"][str(assets)] = "autoresearch/web_dist"
