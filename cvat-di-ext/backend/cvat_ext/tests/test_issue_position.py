# Copyright (C) CVAT.ai Corporation
#
# SPDX-License-Identifier: MIT

import struct
import unittest
from types import SimpleNamespace
from unittest import mock

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from cvat_ext.issue_gate import (
    MAX_SAFE_INT,
    extract_3d_issue_binding,
    validate_3d_issue_position,
)
from cvat.apps.engine.models import DimensionType, FloatArrayField

# A 3D issue position: a cuboid pose [x, y, z, rx, ry, rz, sx, sy, sz] and padding.
# The UI keeps the server ID of the issue's track + 1 in slot 10 (cvat-ui/src/utils/issue-track.ts),
# and shape ID + 1 in slot 11, so the server must store and return the position without changing any value.
TRACK_ID_SLOT = 10
SHAPE_ID_SLOT = 11


def _bound_position(track_server_id: int) -> list[float]:
    position = [-7.405908575213061, -4.503276485315837, 1.2, 0, 0, -1.7663815842186796]
    position += [4.971926536651928, 2.3124169022914773, 1.79, 0, 0, 0, 0, 0, 0, 0]
    position[TRACK_ID_SLOT] = track_server_id + 1
    return position


def _job_3d(job_id: int = 15) -> SimpleNamespace:
    return SimpleNamespace(
        id=job_id,
        segment=SimpleNamespace(task=SimpleNamespace(dimension=DimensionType.DIM_3D)),
    )


class IssuePositionRoundTripTest(unittest.TestCase):
    def _store_and_load(self, position: list[float]) -> list[float]:
        field = FloatArrayField()
        return list(field.from_db_value(field.get_prep_value(position), None, None))

    def test_database_field_keeps_the_track_id_including_above_float32_and_int32(self):
        # 16_777_219 (> 2^24) is corrupted by float32; 5_000_000_001 (> 2^32) exceeds int32
        canary_ids = (0, 1, 1042, 16_777_219, 2**31 - 1, 5_000_000_001, MAX_SAFE_INT - 1)
        # Prove float32 would corrupt 16_777_219 + 1 = 16_777_220 / 16_777_219
        f32_corrupted = struct.unpack("f", struct.pack("f", float(16_777_219)))[0]
        self.assertNotEqual(int(f32_corrupted), 16_777_219)

        for track_server_id in canary_ids:
            with self.subTest(track_server_id=track_server_id):
                loaded = self._store_and_load(_bound_position(track_server_id))

                self.assertEqual(int(loaded[TRACK_ID_SLOT]), track_server_id + 1)
                self.assertTrue(float(loaded[TRACK_ID_SLOT]).is_integer())
                self.assertEqual(extract_3d_issue_binding(loaded), (track_server_id, None))

    def test_database_field_keeps_the_pose_exactly(self):
        position = _bound_position(1042)
        self.assertEqual(self._store_and_load(position), position)

    def test_api_serializers_keep_the_track_id(self):
        # the position fields of IssueWriteSerializer and IssueReadSerializer
        field = serializers.ListField(child=serializers.FloatField(), allow_empty=False)
        for track_id in (1042, 16_777_219, 5_000_000_001):
            position = _bound_position(track_id)
            written = field.to_internal_value(position)
            read = field.to_representation(self._store_and_load(written))
            self.assertEqual(read, position)
            self.assertEqual(int(read[TRACK_ID_SLOT]), track_id + 1)

    def test_validate_3d_issue_position_guards_padding_precision_and_existence(self):
        job = _job_3d()
        pos = _bound_position(16_777_219)
        with mock.patch("cvat.apps.engine.models.LabeledTrack.objects.filter") as mock_filter:
            mock_filter.return_value.exists.return_value = True
            self.assertEqual(validate_3d_issue_position(pos, job), (16_777_219, None))

            mock_filter.return_value.exists.return_value = False
            with self.assertRaisesRegex(ValidationError, "does not exist in job"):
                validate_3d_issue_position(pos, job)

        # Non-zero padding (e.g. 2D polygon coordinates in slots 12..15) is rejected in 3D
        bad_padding = list(pos)
        bad_padding[12] = 1.0
        with self.assertRaisesRegex(ValidationError, "reserved padding"):
            validate_3d_issue_position(bad_padding, job, check_object_exists=False)

        # Fractional ID is rejected
        bad_frac = list(pos)
        bad_frac[TRACK_ID_SLOT] = 12.5
        with self.assertRaisesRegex(ValidationError, "non-negative integer"):
            validate_3d_issue_position(bad_frac, job, check_object_exists=False)

        # Simultaneous track_id and shape_id is rejected
        both = list(pos)
        both[SHAPE_ID_SLOT] = 5
        with self.assertRaisesRegex(ValidationError, "cannot bind both"):
            validate_3d_issue_position(both, job, check_object_exists=False)
