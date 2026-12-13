"""Host checks of XML inputs and comparison logic, without DD4hep."""
import unittest

from geometry.transforms import RigidTransform, axis_rotation, multiply, transpose
from validation.mosaix_geometry.compare import MODULE, compare
from validation.mosaix_geometry.fixture import compact


def xml_observations(corrected):
    tiles = []
    for tile, node in enumerate(compact(corrected).findall(".//module_component")):
        position = tuple(float(node.find("position").get(axis).removesuffix("*mm")) for axis in "xyz")
        rotation = node.find("rotation")
        axes = multiply(axis_rotation("x", float(rotation.get("x"))),
                        multiply(axis_rotation("y", float(rotation.get("y"))),
                                 axis_rotation("z", float(rotation.get("z")))))
        pose = MODULE @ RigidTransform(axes, position, "module", f"tile{tile}")
        column, row, normal = transpose(pose.rotation)
        base = 201 | (1 << 17) | ((tile + 1) << 23)
        tiles.append(dict(tile=tile, volume_id=base, cell_ids=[base, base | (155 << 32) | (443 << 40)],
                          center=pose.translation, column=column, row=row, normal=normal))
    return dict(conversion_passed=True, tiles=tiles)


class FixtureTest(unittest.TestCase):
    def test_encoded_xml_poses_match_rigid_update(self):
        compare(xml_observations(False), xml_observations(True))

    def test_altered_cell_id_is_rejected(self):
        corrected = xml_observations(True)
        corrected["tiles"][1]["cell_ids"].pop()
        with self.assertRaisesRegex(ValueError, "identity changed"):
            compare(xml_observations(False), corrected)
