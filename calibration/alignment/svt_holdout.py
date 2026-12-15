"""SVT Global Y adapter for the detector-independent live candidate mailbox."""

import json
import math
from pathlib import Path

from calibration.reconstruction.operations import channel_values, environment
from geometry.operations import displaced_xml, geometry_audit
from research_common import digest, execute, write_json


def holdout_identities(root):
    import ROOT  # Load the runtime dictionaries before PODIO.
    from podio import reading

    reader = reading.get_reader(str(root))
    identities = []
    for frame in reader.get("events"):
        header = frame.get("EventHeader")[0]
        identities.append((int(header.getRunNumber()), int(header.getEventNumber())))
    if not identities or len(identities) != len(set(identities)):
        raise ValueError("Empty or duplicate holdout event identities")
    return set(identities)


def reconstruct_holdout(build, job, geometry, source, identities):
    job.mkdir()
    command = [
        "eicrecon", "-Pplugins_to_ignore=default",
        "-Pplugins=log,dd4hep,evaluator,acts,algorithms_init,beam,podio,TelescopeTracking",
        "-Pnthreads=1", f"-Pdd4hep:xml_files={geometry}", "-Pacts:MaterialMap=",
        "-PTelescopeTracking:channelInput=true", "-PTelescopeAudit:multipleEvents=true",
        "-PTelescopeAudit:inputOrigin=geant4", "-PTelescopeAudit:geometryAwareHoles=true",
        "-PTelescopeTracking:TelescopeCKF:Chi2CutOff=1000.0",
        f"-PTelescopeAudit:output={job / 'audit.json'}",
        f"-Ppodio:output_file={job / 'reco.root'}",
        "-Ppodio:output_collections=EventHeader,TelescopeChannels,TelescopeHits,TelescopeTracks",
        source,
    ]
    execute(command, job, env=environment(build))
    if (holdout_identities(job / "reco.root") != identities
            or sorted(channel_values(job / "reco.root")) != sorted(channel_values(source))):
        raise ValueError("Holdout reconstruction changed the input identities or payload")
    audit = json.loads((job / "audit.json").read_text())
    events = {(e["run_number"], e["event_number"]): e for e in audit["events"]}
    if set(events) != identities or len(audit["events"]) != len(identities):
        raise ValueError("Holdout track audit has missing or duplicate events")
    return {identity: e for identity, e in events.items() if e["accepted"]}


def compare_holdout(before, after, count):
    matched = before.keys() & after.keys()
    if not matched:
        raise ValueError("Holdout has no matched accepted tracks")
    metrics = {}
    for name, source in (("before", before), ("after", after)):
        chi2 = [source[key]["chi2"] for key in matched]
        residuals = [coordinate for key in matched for state in source[key]["smoothed_states"]
                     for coordinate in state["residual_mm"]]
        if not residuals or not all(math.isfinite(x) for x in chi2 + residuals):
            raise ValueError("Non-finite or missing holdout track metrics")
        metrics[name] = {"efficiency": len(source) / count, "mean_chi2": math.fsum(chi2) / len(chi2),
                         "residual_rms_mm": math.sqrt(math.fsum(x*x for x in residuals) / len(residuals))}
    a, b = metrics["before"], metrics["after"]
    passed = (before.keys() <= after.keys()
              and b["mean_chi2"] < a["mean_chi2"]
              and b["residual_rms_mm"] < a["residual_rms_mm"])
    return {"passed": passed, "input_events": count, "matched_tracks": len(matched), **metrics}


def validate_svt_batch(job, build, parent_geometry, holdout, identities, training, config, corrections):
    if set(training) & identities:
        raise ValueError("Holdout overlaps the fitting batch")
    params = config["parameters"]
    if (len(params) != 1 or params[0]["system"] != 31 or params[0]["axis"] != "global_y"
            or params[0]["unit"] != "mm" or params[0]["pivot"] != "sensitive_surface_center"):
        raise ValueError("This holdout adapter supports the SVT single-layer Global Y profile")
    parameter = params[0]
    dy = corrections[parameter["label"]]
    if not math.isfinite(dy):
        raise ValueError("Invalid Pede displacement")
    original = digest(holdout)
    candidate = job / "candidate.xml"
    displaced_xml(parent_geometry, candidate, {parameter["layer"]: dy}, allowed_layers=(parameter["layer"],))
    geometry_audit(build, job / "candidate-geometry-audit", candidate, config=config)
    before = reconstruct_holdout(build, job / "holdout-before", parent_geometry, holdout, identities)
    after = reconstruct_holdout(build, job / "holdout-after", candidate, holdout, identities)
    if digest(holdout) != original:
        raise ValueError("Holdout changed during validation")
    comparison = compare_holdout(before, after, len(identities))
    write_json(job / "holdout-comparison.json", {**comparison, "holdout_sha256": original})
    return comparison["passed"], candidate, [
        {"volume_id": parameter["volume_id"], "translation_mm": [0., dy, 0.],
         "rotation_vector_rad": [0., 0., 0.]}
    ]
