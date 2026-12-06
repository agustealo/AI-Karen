"""Shared qualification-only profile admission; no runtime or network dependencies."""


# Qualification-only approved repository and upstream preset identities.
LAYOUT_PROFILES = {
    "heron": ("docling-project/docling-layout-heron", "layout_heron_default"),
    "heron-101": ("docling-project/docling-layout-heron-101", "layout_heron_101"),
    "egret-medium": ("docling-project/docling-layout-egret-medium", "layout_egret_medium"),
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def select_models(manifest: dict, profile: str) -> list[dict]:
    require(manifest["schema_version"] == 1 and manifest["scope"] == "qualification_only",
            "unexpected candidate manifest")
    require(len(manifest["models"]) == 2, "unexpected model count")
    baseline = {model["role"]: model for model in manifest["models"]}
    require(set(baseline) == {"layout", "table_structure"}, "unexpected model roles")
    require(profile in LAYOUT_PROFILES, "unknown layout profile")
    layout_repo, _ = LAYOUT_PROFILES[profile]
    layout = baseline["layout"] if profile == "heron" else manifest["layout_alternatives"][profile]
    require(layout["role"] == "layout" and layout["repo_id"] == layout_repo,
            "layout profile mismatch")
    require(baseline["table_structure"]["repo_id"] == "docling-project/docling-models",
            "table profile mismatch")
    return [layout, baseline["table_structure"]]

