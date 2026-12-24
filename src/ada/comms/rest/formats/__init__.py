"""Per-job-kind format handlers for the conversion worker.

Importing this package registers every built-in handler (in the order the old dispatch chain
tested them) plus the registry-backed converter fallback. See :mod:`.registry` for the contract.
"""

from __future__ import annotations

from . import (
    asset_build,
    asset_overview,
    asset_publish,
    clash_check,
    clash_check_asset,
    clash_check_group,
    clash_contacts,
    clash_detail,
    component,
    convert,
    engine_build,
    equipment,
    export_search,
    export_selection,
    fea,
    fea_object,
    fem_partition,
    geometry_compare,
    issue_bundle,
    parity,
    plugin,
    procedural_build,
    procedural_detail,
    procedural_export,
    simulation,
    utility,
)
from .registry import (
    FormatHandler,
    JobContext,
    SourceFormatHandler,
    SyntheticFormatHandler,
    UnknownJobKind,
    handlers,
    register,
    registered_kinds,
    resolve,
    synthetic_kinds,
)

# Synthetic (sourceless) kinds — dispatched before any source download.
register(component.ComponentBuildHandler())
register(asset_build.AssetBuildHandler())
register(asset_publish.AssetPublishHandler())
register(asset_overview.AssetOverviewHandler())
register(procedural_build.ProceduralBuildHandler())
register(plugin.PluginJobHandler())
register(procedural_detail.ProceduralDetailHandler())
register(procedural_detail.ProceduralRelocationsHandler())
register(procedural_export.ProceduralExportXlsxHandler())
register(procedural_export.ProceduralExportModelHandler())
register(procedural_export.ProceduralImportXlsxHandler())
register(equipment.EquipmentBboxHandler())
register(engine_build.ProceduralEngineBuildHandler())
# Synthetic: the model comes from a provider that reads its own format, so there is no source
# file to stream and no extension to dispatch on (see the module docstring).
register(clash_check_asset.ClashCheckAssetHandler())
# Synthetic too, with no single source at all: a group's members come from several files and
# nodes, each read through the storage facade (see the module docstring); its detail likewise.
register(clash_check_group.ClashCheckGroupHandler())
register(clash_detail.ClashDetailGroupHandler())
# Synthetic: a convex-contact run measures the viewer GLB and reads a target's members through the
# storage facade; a detail reads both back from the run (see the module docstring).
register(clash_contacts.ClashContactsHandler())
# Synthetic for the same reason: a published node's selection is read by its provider.
register(export_selection.ExportSelectionAssetHandler())
# And several elements as one file: a group's members, read like a group clash check's.
register(export_selection.ExportSelectionGroupHandler())
# And a node's selection in its provider's own format, written by the provider.
register(export_selection.AssetDownloadHandler())
# Synthetic as well: attribute-search hits, each read through the geometry provider's concepts
# and written as IFC into the user's target scope.
register(export_search.ExportSearchAssetHandler())
# Synthetic: two providers' built GLBs of one collection, compared element by element.
register(geometry_compare.GeometryCompareHandler())
# Synthetic: a simulation provider's run. Its inputs are named by the run record and read
# through the provider's context (see the module docstring).
register(simulation.SimulationRunHandler())
# Synthetic: an audit issue's debug bundle, built from audit rows and uploaded to the forge.
register(issue_bundle.IssueBundleHandler())
# Source-backed kinds that are not registry conversions.
register(utility.UtilityHandler())
register(fea.FeaArtefactsHandler())
register(fea.FeaMetaHandler())
register(fea.FeaSourceIndexHandler())
# Synthetic: a lazy load combination is superposed from the base bake in storage; the handler
# fetches the source itself, and only for a recipe that needs the raw records.
register(fea.FeaCaseHandler())
register(fea.FeaEnvelopeHandler())
# Synthetic: an ADA Studio FEA object's decks for one solver; it reads the object and its mesh itself.
register(fea_object.FeaObjectExportHandler())
# Synthetic: FEM > Partition's partition run (its source is a specs document it reads itself) and
# the quality of a run's mesh.
register(fem_partition.FemPartitionHandler())
# The same run, its bodies taken from a selection of loaded models.
register(fem_partition.FemPartitionSelectionHandler())
register(fem_partition.FemQualityHandler())
register(parity.ParityHandler())
register(clash_check.ClashCheckHandler())
register(clash_detail.ClashDetailHandler())
register(export_selection.ExportSelectionHandler())
# Everything else: the ConverterRegistry-backed convert() path.
register(convert.ConvertHandler(), fallback=True)

__all__ = [
    "FormatHandler",
    "JobContext",
    "SourceFormatHandler",
    "SyntheticFormatHandler",
    "UnknownJobKind",
    "handlers",
    "register",
    "registered_kinds",
    "resolve",
    "synthetic_kinds",
]
