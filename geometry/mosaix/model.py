"""Shared MOSAIX placement model and DD4hep compact renderer."""
import copy
import itertools
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from geometry.placements import xml_number
from geometry.transforms import RigidTransform, axis_rotation, rotation_exp, transpose
from .cellid import COLUMNS, DESCRIPTOR, MAX_LAYERS, MIN_LAYERS, ROWS, SYSTEM, TILES, encode, decode

REPO = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = Path(__file__).with_name("development.json")
READOUT = "MosaixHits"
MODULE_AXES = ((0, 0, 1), (-1, 0, 0), (0, -1, 0))
DEFAULT_PITCH = (0.0228, 0.0208)
DEFAULT_THICKNESS = 0.05
TOLERANCE = 1e-9  # mm


def finite_vector(values, count, name, *, positive=False):
    if not isinstance(values, (list, tuple)) or len(values) != count or any(
        type(value) not in (int, float) or not math.isfinite(value) or (positive and value <= 0)
        for value in values
    ):
        raise ValueError(f"Invalid {name}")


def validate_config(config):
    required = {"layer_x_mm", "module_size_mm", "tube_radial_margins_mm", "tube_length_mm"}
    optional = {"daq_planes", "flip_layers_x", "flip_tile_row_layers", "passive_plane05_x_mm",
                "tile_spacing_mm", "tile_poses", "tile_row_orientation", "pixel_pitch_mm",
                "sensor_thickness_mm", "updates"}
    if not isinstance(config, dict) or required - config.keys() or config.keys() - required - optional:
        raise ValueError("Unexpected MOSAIX geometry configuration fields")
    config = copy.deepcopy(config)
    centers = config["layer_x_mm"]
    if not isinstance(centers, (list, tuple)) or not MIN_LAYERS <= len(centers) <= MAX_LAYERS:
        raise ValueError(f"Expected {MIN_LAYERS} to {MAX_LAYERS} layer_x_mm entries")
    count = len(centers)
    finite_vector(centers, count, "layer_x_mm", positive=True)
    for key in ("flip_layers_x", "flip_tile_row_layers"):
        flips = config.get(key, [])
        if not isinstance(flips, list) or any(type(i) is not int or not 0 <= i < count for i in flips):
            raise ValueError(f"{key} must be an array of layer indices 0–{count - 1}")
    if "daq_planes" in config:
        from .planes import PLANE06, plane_order
        order = plane_order(config["daq_planes"], count=count)
        if order == PLANE06 and "passive_plane05_x_mm" not in config:
            raise ValueError("The Plane 06 layout must retain passive Plane 05")
    if "passive_plane05_x_mm" in config:
        finite_vector([config["passive_plane05_x_mm"]], 1, "passive_plane05_x_mm", positive=True)
        if 5 in config.get("daq_planes", range(count)):
            raise ValueError("Plane 05 cannot be both active and passive")
    finite_vector(config["module_size_mm"], 3, "module_size_mm", positive=True)
    finite_vector(config["tube_radial_margins_mm"], 2, "tube_radial_margins_mm", positive=True)
    finite_vector([config["tube_length_mm"]], 1, "tube_length_mm", positive=True)
    finite_vector(config.setdefault("pixel_pitch_mm", list(DEFAULT_PITCH)),
                  2, "pixel_pitch_mm", positive=True)
    finite_vector([config.setdefault("sensor_thickness_mm", DEFAULT_THICKNESS)],
                  1, "sensor_thickness_mm", positive=True)
    if config.get("tile_row_orientation", "alternating") not in ("uniform", "alternating"):
        raise ValueError("tile_row_orientation must be uniform or alternating")
    if ("tile_poses" in config) == ("tile_spacing_mm" in config):
        raise ValueError("Specify exactly one of tile_spacing_mm or tile_poses")
    if "tile_spacing_mm" in config:
        finite_vector(config["tile_spacing_mm"], 2, "tile_spacing_mm", positive=True)
    else:
        placements = config["tile_poses"]
        if not isinstance(placements, list) or len(placements) != TILES:
            raise ValueError("Require 12 tile_poses in logical Tile order")
        for placement in placements:
            if not isinstance(placement, dict) or set(placement) != {"center_mm", "rotation_vector_rad"}:
                raise ValueError("Invalid tile pose fields")
            finite_vector(placement["center_mm"], 3, "tile center_mm")
            finite_vector(placement["rotation_vector_rad"], 3, "tile rotation_vector_rad")
    updates = config.setdefault("updates", [])
    if not isinstance(updates, list) or not all(isinstance(batch, dict) for batch in updates):
        raise ValueError("Expected an ordered list of Layer update mappings")
    for batch in updates:
        for layer, update in batch.items():
            if layer not in tuple(map(str, range(count))):
                raise ValueError(f"Invalid layer in update: {layer}")
            if not isinstance(update, dict) or set(update) != {"translation_mm", "rotation_vector_rad"}:
                raise ValueError(f"Invalid update fields for layer {layer}")
            finite_vector(update["translation_mm"], 3, "translation_mm")
            finite_vector(update["rotation_vector_rad"], 3, "rotation_vector_rad")
    return config


def load_config(path=DEFAULT_CONFIG):
    """Read MOSAIX geometry settings from JSON and validate their schema."""
    return validate_config(json.loads(Path(path).read_text()))


def layer_frame(radius, layer):
    """Nominal global placement of a module in the +X Barrel layout."""
    return RigidTransform(MODULE_AXES, (radius, 0., 0.), child=f"layer{layer}")


def pose_frames(config):
    """Apply ordered Global corrections about the current Layer pivot."""
    current = [layer_frame(x, layer) for layer, x in enumerate(config["layer_x_mm"])]
    # Installation precedes alignment. Rotate each selected layer once about
    # its own global Z axis, reversing monitoring X (global Y) and the normal.
    for layer in set(config.get("flip_layers_x", [])):
        frame = current[layer]
        current[layer] = frame.updated(axis_rotation("z", math.pi), pivot=frame.translation)
    poses = {"nominal": current}
    for index, updates in enumerate(config["updates"], 1):
        name = {1: "corrected", 2: "repeated"}.get(index, f"update_{index}")
        updated = current.copy()
        for layer, change in updates.items():
            pivot = current[int(layer)]
            updated[int(layer)] = pivot.updated(rotation_exp(change["rotation_vector_rad"]),
                                                change["translation_mm"], pivot.translation)
        poses[name] = current = updated
    return poses


def tile_size(config):
    pitch_x, pitch_y = config["pixel_pitch_mm"]
    return COLUMNS * pitch_x, ROWS * pitch_y, config["sensor_thickness_mm"]


def nominal_tiles(layer, config):
    if "tile_poses" in config:
        tiles = [
            RigidTransform(rotation_exp(pose["rotation_vector_rad"]), pose["center_mm"],
                           parent=f"layer{layer}", child=f"L{layer}T{tile}")
            for tile, pose in enumerate(config["tile_poses"])
        ]
    else:
        column_spacing, row_spacing = config["tile_spacing_mm"]
        width, length, _ = tile_size(config)
        if column_spacing < width + TOLERANCE or row_spacing < length + TOLERANCE:
            raise ValueError("Nominal tile spacing would overlap or touch")
        # Older JSON files omitted the setting and rotated odd tiles about Z.
        # A half-turn about Y reverses the same column axis but preserves rows.
        odd_axis = "y" if config.get("tile_row_orientation") == "uniform" else "z"
        tiles = [
            RigidTransform(axis_rotation(odd_axis, math.pi * (tile % 2)),
                           ((tile % 6 - 2.5) * column_spacing, (tile // 6 - 0.5) * row_spacing, 0.),
                           parent=f"layer{layer}", child=f"L{layer}T{tile}")
            for tile in range(TILES)
        ]
    if layer in config.get("flip_tile_row_layers", []):
        # Rotate about each tile's own column axis, including custom tile poses.
        turn = axis_rotation("x", math.pi)
        tiles = [tile.updated(turn, frame="local") for tile in tiles]
    return tiles


def xml_angles(rotation):
    """Pinned DD4hep component chart Rx(xml.x) Ry(xml.y) Rz(xml.z)."""
    cy = math.hypot(rotation[0][0], rotation[0][1])
    if cy < 1e-6:
        raise ValueError("Ambiguous near-singular component rotation chart")
    return (math.atan2(-rotation[1][2], rotation[2][2]),
            math.atan2(rotation[0][2], cy),
            math.atan2(-rotation[0][1], rotation[0][0]))


def half_extent(rotation, half_size):
    return tuple(sum(abs(value) * half for value, half in zip(row, half_size)) for row in rotation)


def ensure_nonoverlap(tiles, half_size):
    # Disjoint layer-local bounding boxes conservatively guarantee disjoint tiles.
    extents = [half_extent(tile.rotation, half_size) for tile in tiles]
    for i, j in itertools.combinations(range(TILES), 2):
        if all(abs(a - b) < x + y + TOLERANCE
               for a, b, x, y in zip(tiles[i].translation, tiles[j].translation, extents[i], extents[j])):
            raise ValueError(f"{tiles[i].child} and {tiles[j].child} have overlapping bounding boxes")


def ensure_tile_contained(tile, half_size, half_module):
    extent = half_extent(tile.rotation, half_size)
    if any(abs(center) + part > limit - TOLERANCE
           for center, part, limit in zip(tile.translation, extent, half_module)):
        raise ValueError(f"{tile.child} exceeds Air module containment")


def module_placement(radius, layer, frame, tiles):
    """Factor tiny component rotations through the Air module, preserving global poses."""
    nominal = layer_frame(radius, layer)
    poses = [frame @ tile for tile in tiles]

    def small(local):
        # DD4hep Volume::placeVolume can drop rotations close to identity.
        distance = max(abs(v - (i == j)) for i, row in enumerate(local.rotation)
                       for j, v in enumerate(row))
        return 0 < distance <= 2e-6

    for tilt in (0., 1e-4, -1e-4):
        module = nominal if not tilt else nominal.updated(axis_rotation("z", tilt), pivot=nominal.translation)
        inverse = module.inverse()
        components = [inverse @ pose for pose in poses]
        if not any(map(small, components)):
            return tilt, components
    raise ValueError("Cannot represent all tile rotations in a common Air module")


def ensure_envelopes_contained(root, config, layer_count, tilts=None):
    constants = {node.get("name"): node.get("value") for node in root.findall("./define/constant")}
    world = root.find("./world/shape")
    world_half = [xml_number(world.get(f"d{axis}"), constants) for axis in "xyz"]
    half_x, half_y, half_z = (x / 2 for x in config["module_size_mm"])
    inner_margin, outer_margin = config["tube_radial_margins_mm"]
    tube_half = config["tube_length_mm"] / 2
    last_outer = 0
    for layer, x in enumerate(config["layer_x_mm"][:layer_count]):
        inner, outer = x - inner_margin, x + outer_margin
        if inner < last_outer + TOLERANCE:
            raise ValueError("Invalid Tube radius or overlapping neighbouring Layer envelopes")
        if outer > min(world_half[:2]) - TOLERANCE or tube_half > world_half[2] - TOLERANCE:
            raise ValueError("Layer envelope exceeds World bounds")
        tilt = abs(tilts[layer]) if tilts else 0.
        radial = half_z * math.cos(tilt) + half_x * math.sin(tilt)
        transverse = half_x * math.cos(tilt) + half_z * math.sin(tilt)
        if (x - radial < inner + TOLERANCE or math.hypot(x + radial, transverse) > outer - TOLERANCE
                or half_y > tube_half - TOLERANCE):
            raise ValueError("Air module exceeds Tube containment")
        last_outer = outer


def format_mm(value):
    return f"{value:.17g}*mm"


def render_compact(config, frames, *, name, detector_name, readout, acts_metadata):
    root = ET.parse(REPO / "geometry/nominal/seven_layer_telescope.xml").getroot()
    root.find("info").set("name", detector_name)
    root.find("info").set("title", f"Synthetic MOSAIX geometry ({name})")
    # Retain downstream passive material without extending the sensitive ACTS layer range.
    sensitive_count = len(frames)
    if sensitive_count == len(config["layer_x_mm"]) and "passive_plane05_x_mm" in config:
        x = config["passive_plane05_x_mm"]
        config = dict(config, layer_x_mm=[*config["layer_x_mm"], x])
        frames = [*frames, layer_frame(x, sensitive_count)]
    tiles_by_layer = [nominal_tiles(i, config) for i in range(len(frames))]
    placements = [module_placement(config["layer_x_mm"][i], i, frame, tiles_by_layer[i])
                  for i, frame in enumerate(frames)]
    ensure_envelopes_contained(root, config, len(frames), [tilt for tilt, _ in placements])
    # DDSim uses these existing general quantities for MC-particle bookkeeping.
    define = root.find("define")
    outer = config["layer_x_mm"][len(frames) - 1] + config["tube_radial_margins_mm"][1]
    define.find("./constant[@name='tracker_region_rmax']").set("value", format_mm(outer))
    define.find("./constant[@name='tracker_region_zmax']").set("value", format_mm(config["tube_length_mm"] / 2))

    detectors = root.find("detectors")
    detectors.clear()
    assembly = ET.SubElement(detectors, "detector", id="25", name="Vertex",
                             type="DD4hep_SubdetectorAssembly")
    ET.SubElement(assembly, "composite", name=detector_name)
    detector = ET.SubElement(detectors, "detector", id=str(SYSTEM), name=detector_name,
                             type="DD4hep_SiTrackerBarrel", readout=readout)
    width, length, thickness = tile_size(config)
    half_size = (width / 2, length / 2, thickness / 2)
    half_module = tuple(value / 2 for value in config["module_size_mm"])
    inner_margin, outer_margin = config["tube_radial_margins_mm"]
    expected = []
    for layer, frame in enumerate(frames):
        sensitive = layer < sensitive_count
        radius = config["layer_x_mm"][layer]
        module_name = "FixtureRSU" if len(frames) == 1 else f"FixtureRSUL{layer}"
        module = ET.SubElement(detector, "module", name=module_name)
        ET.SubElement(module, "module_envelope", **{
            key: format_mm(value)
            for key, value in zip(("width", "length", "thickness"), config["module_size_mm"])
        })
        tilt, components = placements[layer]
        tiles = tiles_by_layer[layer]
        ensure_nonoverlap(tiles, half_size)
        for tile, local in enumerate(tiles):
            global_pose = frame @ local
            placed = components[tile]
            ensure_tile_contained(placed, half_size, half_module)
            component = ET.SubElement(module, "module_component", width=format_mm(width),
                                      length=format_mm(length), thickness=format_mm(thickness),
                                      material="Silicon", sensitive="true" if sensitive else "false")
            ET.SubElement(component, "position", **{
                axis: format_mm(value) for axis, value in zip("xyz", placed.translation)
            })
            ET.SubElement(component, "rotation", **{
                axis: f"{value:.17g}" for axis, value in zip("xyz", xml_angles(placed.rotation))
            })
            if not sensitive:
                continue
            column, row, normal = transpose(global_pose.rotation)
            expected.append(dict(layer=layer, tile=tile, center=global_pose.translation,
                                 column=column, row=row, normal=normal))
        layout = ET.SubElement(detector, "layer", id=str(layer), module=module_name)
        ET.SubElement(layout, "barrel_envelope", inner_r=format_mm(radius - inner_margin),
                      outer_r=format_mm(radius + outer_margin),
                      z_length=format_mm(config["tube_length_mm"]))
        ET.SubElement(layout, "rphi_layout", phi0="0", phi_tilt=f"{tilt:.17g}", nphi="1",
                      rc=format_mm(radius), dr="0")
        ET.SubElement(layout, "z_layout", dr="0", z0="0", nz="1")
    readouts = root.find("readouts")
    readouts.clear()
    readout_node = ET.SubElement(readouts, "readout", name=readout)
    pitch_x, pitch_y = config["pixel_pitch_mm"]
    ET.SubElement(readout_node, "segmentation", type="CartesianGridXY",
                  identifier_x="column", identifier_y="row",
                  grid_size_x=format_mm(pitch_x), grid_size_y=format_mm(pitch_y),
                  offset_x=format_mm(-(COLUMNS - 1) / 2 * pitch_x),
                  offset_y=format_mm(-(ROWS - 1) / 2 * pitch_y))
    ET.SubElement(readout_node, "id").text = DESCRIPTOR

    plugins = root.find("plugins")
    plugins.clear()
    if acts_metadata:
        pattern = "^layer0$" if sensitive_count == 1 else f"^layer[0-{sensitive_count - 1}]$"
        for namespace, args in (
            ("TestbenchBarrelMetadata", (detector_name, "XYZ")),
            ("DD4hep_ParametersPlugin", (detector_name, f"layer_pattern: str={pattern}")),
        ):
            plugin = ET.SubElement(plugins, "plugin", name=namespace)
            for value in args:
                ET.SubElement(plugin, "argument", value=value)
    ET.indent(root)
    return ET.ElementTree(root), expected


class Geometry:
    """MOSAIX detector geometry with all physical values in mm."""

    descriptor = DESCRIPTOR
    readout = READOUT

    def __init__(self, config=None, *, pose="nominal"):
        config = load_config() if config is None else validate_config(config)
        poses = pose_frames(config)
        if pose not in poses:
            raise ValueError(f"Unknown MOSAIX pose {pose!r}; available: {', '.join(poses)}")
        self._config = config
        self._poses = poses[pose]
        self._pose_name = pose
        self._tiles = [nominal_tiles(layer, config) for layer in range(self.layer_count)]

    @property
    def layer_count(self):
        return len(self._poses)

    def _check_layer(self, layer):
        if type(layer) is not int or not 0 <= layer < self.layer_count:
            raise ValueError(f"Layer {layer} outside configured MOSAIX geometry")

    def encode(self, layer, tile, column, row):
        self._check_layer(layer)
        return encode(layer, tile, column, row)

    def decode(self, cellid):
        address = decode(cellid)
        self._check_layer(address[0])
        return address

    def volume_id(self, cellid):
        layer, tile, _, _ = self.decode(cellid)
        return encode(layer, tile, 0, 0)

    @property
    def config(self):
        return copy.deepcopy(self._config)

    @property
    def tile_size_mm(self):
        return tile_size(self._config)

    def layer_pose(self, layer):
        self._check_layer(layer)
        return self._poses[layer]

    def tile_pose(self, layer, tile):
        self.encode(layer, tile, 0, 0)
        return self._poses[layer] @ self._tiles[layer][tile]

    def pixel_local(self, column, row):
        encode(0, 0, column, row)
        pitch_x, pitch_y = self._config["pixel_pitch_mm"]
        return (column - (COLUMNS - 1) / 2) * pitch_x, (row - (ROWS - 1) / 2) * pitch_y, 0.

    def pixel_global(self, layer, tile, column, row):
        return self.tile_pose(layer, tile).apply(self.pixel_local(column, row))

    def compact(self, *, acts_metadata=False):
        """Build a compact tree. ACTS metadata is optional and needs its compiled plugin."""
        tree, _ = render_compact(self._config, self._poses, name=self._pose_name,
                                 detector_name="Mosaix", readout=self.readout,
                                 acts_metadata=acts_metadata)
        return tree

    def write_xml(self, path, *, acts_metadata=False):
        """Write a new compact XML, refusing to overwrite an existing file."""
        tree = self.compact(acts_metadata=acts_metadata)
        with Path(path).open("xb") as destination:
            tree.write(destination, encoding="utf-8", xml_declaration=True)
