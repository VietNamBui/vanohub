"""
core_3d: 3D LiDAR & Point Cloud QA/QC Core Mathematical & Algorithmic Engine.

Modules:
- cuboid9: 9-DOF Bounding Cuboid Representation & CVAT 16-elem array conversion
- rotation: Geodesic rotation distance on SO(3), Euler-Quaternion-Matrix conversion
- geometry_3d: Analytic 3D geometry, OBB corner generation, Point-in-OBB, world transforms
- ground_plane: GPF (Zermas et al.) and RANSAC ground plane fitting & road snapping
- observability: Range-dependent point density decay (1/r^2), track lifecycle (G08, G16)
- track: Ego-motion compensation, world frame kinematic continuity, interpolation
- policy: PolicyRules parser for G01-G16 standards
- projection: Multi-camera optical projection, near-plane clipping
- checker_9dof: Tier-1 9-DOF Deterministic Referee & autofix proposal generation
"""

from .cuboid9 import Cuboid9, BOX_EDGES, MAX_7DOF_ROLL_PITCH_RAD
from .rotation import (
    euler_xyz_to_matrix,
    matrix_to_euler_xyz,
    matrix_to_quaternion,
    quaternion_to_matrix,
    rotation_angle,
    geodesic_distance,
    rot_z,
    slerp,
    invert_rigid,
    transform_points,
)
from .geometry_3d import (
    get_cuboid_corners,
    points_in_cuboid,
    transform_box_to_world,
    audit_visible_face_tightness,
)
from .ground_plane import (
    fit_ground_plane_gpf,
    fit_ground_plane_ransac,
    snap_cuboid_to_road_and_orient,
    GroundSegmentationResult,
    ConcentricZoneGroundModel,
    audit_ground_contact_asymmetric,
)
from .range_image import (
    SphericalRangeImage,
    BoxVisibility,
    evaluate_box_visibility,
    discover_unlabeled_foreground,
)
from .lshape import (
    LShapeFit,
    fit_bev_lshape_closeness,
    audit_static_lshape_yaw,
)
from .observability import (
    ExpectedPointsModel,
    TrackLifecycleEvaluator,
)
from .track import (
    Track,
    TrackFrame,
    KeyShape,
    EgoPoses,
    EgoFrame,
    CanonicalPointCloud,
    accumulate_canonical_points,
    audit_canonical_track_drift,
)
from .kinematics_rts import (
    RTSDiagnostics,
    rts_smooth_track_world,
)
from .policy import PolicyRules
from .projection import (
    CameraModel,
    CameraRig,
    CuboidProjection,
    ViewSelection,
    padded_crop_rect,
    audit_frustum_2d_3d_consistency,
)
from .checker_9dof import (
    Checker9DOF,
    Finding9DOF,
    FindingComponent,
    FindingRoute,
)
from .triage_3d import (
    bev_iou_oriented,
    iou_3d_oriented,
    score_3d_frame_pd,
    wilson_lower_bound,
    wilson_prefix_priority,
    rank_3d_frames_wilson,
)
from .error_taxonomy import (
    ErrorTaxonomy,
    TaxonomyError,
    TaxonomyParameterMissing,
    TaxonomyErrorType,
    TaxonomyEvaluability,
    coerce_float64,
    map_finding_to_taxonomy,
    fit_peer_cuboid_ground_plane,
    check_track_tilt,
    check_required_attributes,
    check_fragmented_tracks,
    validate_datumaro_3d_export,
    build_skzhod_matrix,
    export_skzhod_xlsx,
)
from .snapshot_diff import (
    SnapshotDiffConfig,
    aligned_size_error,
    compute_snapshot_diff,
    analyze_snapshot_chain,
    compute_frame_bev_diff,
)
from .linter_7dof import (
    lint_box_points,
    lint_cvat_data,
    run_self_verification as run_7dof_linter_self_verification,
)

__all__ = [
    "Cuboid9",
    "BOX_EDGES",
    "MAX_7DOF_ROLL_PITCH_RAD",
    "euler_xyz_to_matrix",
    "matrix_to_euler_xyz",
    "matrix_to_quaternion",
    "quaternion_to_matrix",
    "rotation_angle",
    "geodesic_distance",
    "rot_z",
    "slerp",
    "invert_rigid",
    "transform_points",
    "get_cuboid_corners",
    "points_in_cuboid",
    "transform_box_to_world",
    "audit_visible_face_tightness",
    "fit_ground_plane_gpf",
    "fit_ground_plane_ransac",
    "snap_cuboid_to_road_and_orient",
    "GroundSegmentationResult",
    "ConcentricZoneGroundModel",
    "audit_ground_contact_asymmetric",
    "SphericalRangeImage",
    "BoxVisibility",
    "evaluate_box_visibility",
    "discover_unlabeled_foreground",
    "LShapeFit",
    "fit_bev_lshape_closeness",
    "audit_static_lshape_yaw",
    "ExpectedPointsModel",
    "TrackLifecycleEvaluator",
    "Track",
    "TrackFrame",
    "KeyShape",
    "EgoPoses",
    "EgoFrame",
    "CanonicalPointCloud",
    "accumulate_canonical_points",
    "audit_canonical_track_drift",
    "RTSDiagnostics",
    "rts_smooth_track_world",
    "PolicyRules",
    "CameraModel",
    "CameraRig",
    "CuboidProjection",
    "ViewSelection",
    "padded_crop_rect",
    "audit_frustum_2d_3d_consistency",
    "Checker9DOF",
    "Finding9DOF",
    "FindingComponent",
    "FindingRoute",
    "bev_iou_oriented",
    "iou_3d_oriented",
    "score_3d_frame_pd",
    "wilson_lower_bound",
    "wilson_prefix_priority",
    "rank_3d_frames_wilson",
    "SnapshotDiffConfig",
    "aligned_size_error",
    "compute_snapshot_diff",
    "analyze_snapshot_chain",
    "compute_frame_bev_diff",
    "lint_box_points",
    "lint_cvat_data",
    "run_7dof_linter_self_verification",
]
