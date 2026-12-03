// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { parseParamsTag, stripParamsTag } from './issue-params';

export interface IssueTaxonomyCode {
    code: string;
    name: string;
    category: string;
    owner: string;
    severity: string;
    targetScope?: string;
}

export const CLS_UNK_DEFAULT_METADATA: IssueTaxonomyCode = {
    code: 'CLS-UNK',
    name: 'unknown_model',
    category: 'CLS',
    owner: 'escalation',
    severity: 'major',
    targetScope: 'point_cloud',
};

export const CLS_UNCL_DEFAULT_METADATA: IssueTaxonomyCode = {
    code: 'CLS-UNCL',
    name: 'unclear_class_or_attribute',
    category: 'CLS',
    owner: 'escalation',
    severity: 'major',
    targetScope: 'point_cloud',
};

export interface IssueTaxonomy {
    codes: IssueTaxonomyCode[];
}

export function formatSeverityLabel(sev?: string | null): string {
    const norm = (sev || '').trim().toLowerCase();
    if (norm === 'minor') return 'nhẹ';
    if (norm === 'critical') return 'nghiêm trọng';
    return 'nặng';
}

export interface DefectChoice {
    code: string;
    text: string;
    severity: string;
    category: string;
}

export interface DefectGroup {
    title: string;
    choices: DefectChoice[];
}

const CATEGORY_TITLES: Record<string, string> = {
    EXI: 'Tồn tại',
    CLS: 'Phân lớp',
    GEO: 'Hình học',
    POS: 'Hình học',
    DIM: 'Hình học',
    ROT: 'Hình học',
    BND: 'Hình học',
    ATR: 'Thuộc tính & Che khuất',
    OCC: 'Thuộc tính & Che khuất',
    TRK: 'Theo vết',
    LOG: 'Logic',
};

export interface SimplifiedErrorCategory {
    code: string;
    name: string;
    description: string;
    domainTitle?: string;
    icon?: string;
    color?: string;
    inspectionView?: string;
}

export interface SubDefectChoice {
    code: string;
    label: string;
    name: string;
    description: string;
    inspectionView: string;
    severity: 'major' | 'minor' | 'critical';
    trackOnly?: boolean;
}

export interface DomainDefectCategory {
    id: string;
    primaryCode: string;
    name: string;
    icon: string;
    color: string;
    inspectionViews: string;
    description: string;
    defects: SubDefectChoice[];
}

export const CVAT_PALETTE = {
    primary: '#1890ff',
    info: '#0074d9',
    issue: '#ff7300',
    danger: '#ff4136',
    conflict: '#e10602',
    ok: '#61c200',
    neutral: '#979797',
    annotation: '#c1c1c1',
    text: '#303030',
    background1: '#ffffff',
    background2: '#f1f1f1',
    activeBg: '#d8ecff',
    notificationBg: '#d9ecff',
} as const;

export const SEVERITY_COLOR: Record<string, string> = {
    critical: CVAT_PALETTE.danger,
    major: CVAT_PALETTE.issue,
    minor: CVAT_PALETTE.neutral,
};

export const DOMAIN_DEFECT_CATEGORIES: DomainDefectCategory[] = [
    {
        id: 'EXISTENCE',
        primaryCode: 'E1',
        name: 'Thiếu đối tượng',
        icon: '📦',
        color: CVAT_PALETTE.conflict,
        inspectionViews: 'Mọi góc nhìn · Chiếu bằng',
        description: 'Có đối tượng trong dữ liệu LiDAR/ảnh nhưng chưa được gán nhãn',
        defects: [
            {
                code: 'EXI-MISS',
                label: 'Thiếu đối tượng (Bỏ sót)',
                name: 'Thiếu đối tượng',
                description: 'Có đối tượng trong dữ liệu LiDAR/ảnh nhưng chưa được gán nhãn',
                inspectionView: 'Chiếu bằng / Ảnh',
                severity: 'major',
            },
        ],
    },
    {
        id: 'CLASS',
        primaryCode: 'E2',
        name: 'Sai nhãn & Đối tượng mơ hồ',
        icon: '🏷️',
        color: CVAT_PALETTE.info,
        inspectionViews: 'Camera + LiDAR',
        description: 'Gán sai loại đối tượng (CLS-WRG) hoặc đối tượng mơ hồ cần hỏi làm rõ (CLS-UNK)',
        defects: [
            {
                code: 'CLS-WRG',
                label: 'Sai nhãn đối tượng',
                name: 'Sai nhãn đối tượng',
                description: 'Gán sai loại (class) đối tượng',
                inspectionView: 'Camera + LiDAR',
                severity: 'major',
            },
        ],
    },
    {
        id: 'GEOMETRY',
        primaryCode: 'E3',
        name: 'Sai hình học & hướng hộp 3D',
        icon: '📐',
        color: CVAT_PALETTE.issue,
        inspectionViews: 'Trên · Cạnh · Trước',
        description: 'Hướng đầu (GEO-HDG), vị trí (POS-SHIFT), kích thước (DIM-SIZE), góc xoay (ROT-YAW), lệch biên (BND-DRIFT)',
        defects: [
            {
                code: 'GEO-HDG',
                label: 'Sai hướng đầu (Heading)',
                name: 'Sai hướng đầu',
                description: 'Hướng mũi tên đầu hộp bị ngược hoặc sai hướng di chuyển',
                inspectionView: 'Chiếu bằng',
                severity: 'major',
            },
            {
                code: 'POS-SHIFT',
                label: 'Lệch vị trí hộp',
                name: 'Lệch vị trí',
                description: 'Tâm hộp lệch khỏi cụm điểm hoặc vị trí thực của đối tượng',
                inspectionView: 'Chiếu bằng / Cạnh',
                severity: 'major',
            },
            {
                code: 'DIM-SIZE',
                label: 'Sai kích thước hộp',
                name: 'Sai kích thước hộp',
                description: 'Kích thước Dài-Rộng-Cao quá to hoặc quá nhỏ so với đối tượng',
                inspectionView: 'Chiếu bằng / Cạnh / Trước',
                severity: 'major',
            },
            {
                code: 'ROT-YAW',
                label: 'Sai góc xoay',
                name: 'Sai góc xoay',
                description: 'Góc xoay hộp lệch so với trục của đối tượng',
                inspectionView: 'Chiếu bằng / Cạnh',
                severity: 'major',
            },
            {
                code: 'BND-DRIFT',
                label: 'Lệch biên / Không ôm sát',
                name: 'Lệch biên',
                description: 'Biên hộp lệch hoặc không ôm khít cụm điểm đối tượng',
                inspectionView: 'Mọi góc nhìn',
                severity: 'major',
            },
        ],
    },
    {
        id: 'FALSE_POSITIVE',
        primaryCode: 'E4',
        name: 'Gán thừa đối tượng',
        icon: '🚫',
        color: CVAT_PALETTE.neutral,
        inspectionViews: 'Mọi góc nhìn',
        description: 'Vẽ dư hộp 3D/2D hoặc gán nhầm nhiễu điểm LiDAR / nền thành đối tượng',
        defects: [
            {
                code: 'EXI-FP',
                label: 'Gán thừa đối tượng / Hộp dư',
                name: 'Gán thừa đối tượng',
                description: 'Vẽ dư hộp 3D/2D hoặc gán nhầm nhiễu điểm LiDAR / nền thành đối tượng',
                inspectionView: 'Mọi góc nhìn',
                severity: 'minor',
            },
        ],
    },
    {
        id: 'ATTRIBUTE',
        primaryCode: 'E5',
        name: 'Sai thuộc tính & che khuất',
        icon: '⚙️',
        color: CVAT_PALETTE.danger,
        inspectionViews: 'Camera + LiDAR',
        description: 'Chọn sai thuộc tính (ATR-WRG) hoặc đánh sai cờ che khuất (OCC-WRG)',
        defects: [
            {
                code: 'ATR-WRG',
                label: 'Sai thuộc tính',
                name: 'Sai thuộc tính',
                description: 'Chọn sai giá trị thuộc tính của đối tượng',
                inspectionView: 'Camera + LiDAR',
                severity: 'major',
            },
            {
                code: 'OCC-WRG',
                label: 'Sai cờ che khuất',
                name: 'Sai cờ che khuất',
                description: 'Đánh sai mức độ hoặc cờ che khuất (occlusion)',
                inspectionView: 'Ảnh Camera / LiDAR',
                severity: 'minor',
            },
        ],
    },
    {
        id: 'TRACKING',
        primaryCode: 'E6',
        name: 'Lỗi nối track qua các frame',
        icon: '🔗',
        color: CVAT_PALETTE.primary,
        inspectionViews: 'Toàn chuỗi frame',
        description: 'Tráo ID giữa các đối tượng (TRK-IDSW) hoặc đứt một đối tượng thành nhiều track rời (TRK-BRK)',
        defects: [
            {
                code: 'TRK-IDSW',
                label: 'Tráo đổi ID (ID Switch)',
                name: 'Tráo đổi ID',
                description: 'Hai đối tượng bị tráo ID giữa các frame',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-BRK',
                label: 'Đứt đoạn track',
                name: 'Đứt đoạn track',
                description: 'Một đối tượng bị đứt thành nhiều track rời qua các frame',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
        ],
    },
];

export const SIMPLIFIED_ERROR_CATEGORIES: SimplifiedErrorCategory[] = [
    {
        code: 'E1',
        name: 'Thiếu đối tượng',
        description: 'Có đối tượng trong dữ liệu LiDAR/ảnh nhưng chưa được gán nhãn (EXI-MISS)',
        domainTitle: 'Thiếu đối tượng',
        icon: '📦',
        color: CVAT_PALETTE.conflict,
        inspectionView: 'Mọi góc nhìn · Chiếu bằng',
    },
    {
        code: 'E2',
        name: 'Sai nhãn & đối tượng mơ hồ',
        description: 'Gán sai loại đối tượng (CLS-WRG) hoặc đối tượng mơ hồ cần hỏi làm rõ (CLS-UNK)',
        domainTitle: 'Sai nhãn',
        icon: '🏷️',
        color: CVAT_PALETTE.info,
        inspectionView: 'Camera + LiDAR',
    },
    {
        code: 'E3',
        name: 'Sai hình học & hướng hộp 3D',
        description: 'GEO-HDG, POS-SHIFT, DIM-SIZE, ROT-YAW, BND-DRIFT',
        domainTitle: 'Hình học 3D',
        icon: '📐',
        color: CVAT_PALETTE.issue,
        inspectionView: 'Trên · Cạnh · Trước',
    },
    {
        code: 'E4',
        name: 'Gán thừa đối tượng',
        description: 'Vẽ dư hộp 3D/2D hoặc gán nhầm nhiễu điểm LiDAR / nền thành đối tượng (EXI-FP)',
        domainTitle: 'Gán thừa',
        icon: '🚫',
        color: CVAT_PALETTE.neutral,
        inspectionView: 'Mọi góc nhìn',
    },
    {
        code: 'E5',
        name: 'Sai thuộc tính & che khuất',
        description: 'Chọn sai thuộc tính (ATR-WRG) hoặc đánh sai cờ che khuất (OCC-WRG)',
        domainTitle: 'Thuộc tính & Che khuất',
        icon: '⚙️',
        color: CVAT_PALETTE.danger,
        inspectionView: 'Camera + LiDAR',
    },
    {
        code: 'E6',
        name: 'Lỗi nối track qua các frame',
        description: 'Tráo ID (TRK-IDSW) hoặc đứt track thành nhiều đoạn rời (TRK-BRK)',
        domainTitle: 'Theo vết (Track)',
        icon: '🔗',
        color: CVAT_PALETTE.primary,
        inspectionView: 'Toàn chuỗi frame',
    },
];

// Backward-compatible aliases mapping legacy plugin codes onto VanoHub's canonical E1..E6 codes.
export const VANOHUB_CODE_ALIASES: Readonly<Record<string, string>> = Object.freeze({
    'EXI-EXTRA': 'EXI-FP',
    'EXI-EXTR': 'EXI-FP',
    'EXI-DUP': 'EXI-FP',
    'EXI-DUPL': 'EXI-FP',
    'CLS-LABEL': 'CLS-WRG',
    'CLS-WRNG': 'CLS-WRG',
    'CLS-SUB': 'CLS-WRG',
    'GEO-HEAD': 'GEO-HDG',
    'GEO-POS': 'POS-SHIFT',
    'GEO-GND': 'POS-SHIFT',
    'GEO-SIZE': 'DIM-SIZE',
    'GEO-YAW': 'ROT-YAW',
    'GEO-TILT': 'ROT-YAW',
    'GEO-FIT': 'BND-DRIFT',
    'CLS-ATTR': 'ATR-WRG',
    'ATT-MISS': 'ATR-WRG',
    'ATT-VAL': 'ATR-WRG',
    'TRK-FRAG': 'TRK-BRK',
    'TRK-SWCH': 'TRK-IDSW',
});

export function mapToPrimaryCategory(code: string): string {
    const upper = (code || '').toUpperCase().trim();
    if (/^E[1-6]$/.test(upper)) return upper;
    const mapping: Record<string, string> = {
        'EXI-MISS': 'E1',
        'CLS-WRG': 'E2',
        'CLS-LABEL': 'E2',
        'CLS-UNK': 'E2',
        'CLS-UNCL': 'E2',
        'CLS-WRNG': 'E2',
        'CLS-SUB': 'E2',
        'GEO-HDG': 'E3',
        'GEO-HEAD': 'E3',
        'POS-SHIFT': 'E3',
        'GEO-POS': 'E3',
        'GEO-GND': 'E3',
        'DIM-SIZE': 'E3',
        'GEO-SIZE': 'E3',
        'ROT-YAW': 'E3',
        'GEO-YAW': 'E3',
        'GEO-TILT': 'E3',
        'BND-DRIFT': 'E3',
        'GEO-FIT': 'E3',
        'EXI-FP': 'E4',
        'EXI-EXTRA': 'E4',
        'EXI-EXTR': 'E4',
        'EXI-DUP': 'E4',
        'EXI-DUPL': 'E4',
        'ATR-WRG': 'E5',
        'OCC-WRG': 'E5',
        'CLS-ATTR': 'E5',
        'ATT-MISS': 'E5',
        'ATT-VAL': 'E5',
        'LOG-REL': 'E5',
        'LOG-RULE': 'E5',
        'TRK-IDSW': 'E6',
        'TRK-SWCH': 'E6',
        'TRK-BRK': 'E6',
        'TRK-FRAG': 'E6',
        'TRK-SIZE': 'E6',
        'TRK-SCALE': 'E6',
        'TRK-YAW': 'E6',
        'TRK-JUMP': 'E6',
        'TRK-CLS': 'E6',
        'TRK-ATTR': 'E6',
    };
    if (mapping[upper]) return mapping[upper];
    if (upper.startsWith('EXI-MISS') || upper.startsWith('BDD_MISSED')) return 'E1';
    if (
        upper.startsWith('CLS-ATTR') ||
        upper.startsWith('ATR-') ||
        upper.startsWith('OCC-') ||
        upper.startsWith('ATT-') ||
        upper.startsWith('DMS_OCC') ||
        upper.startsWith('LOG-')
    ) {
        return 'E5';
    }
    if (upper.startsWith('CLS-') || upper.startsWith('BDD_INVALID_TAXONOMY')) return 'E2';
    if (
        upper.startsWith('GEO-') ||
        upper.startsWith('POS-') ||
        upper.startsWith('DIM-') ||
        upper.startsWith('ROT-') ||
        upper.startsWith('BND-') ||
        upper.startsWith('BDD_BOX') ||
        /^DMS_0(?:03|04|05|07|08|10)/.test(upper)
    ) {
        return 'E3';
    }
    if (upper.startsWith('EXI-') || upper.startsWith('BDD_DUPLICATE')) return 'E4';
    if (upper.startsWith('TRK-') || /^DMS_00[126]/.test(upper)) return 'E6';
    return 'E5';
}

export interface DefectBadgeInfo {
    code: string;
    categoryCode: string;
    categoryTitle: string;
    defectTitle: string;
    icon: string;
    color: string;
    severity?: string;
    owner?: string;
    targetScope?: string;
    inspectionView?: string;
}

export function getDefectBadgeInfo(rawCodeOrCategory: string): DefectBadgeInfo {
    const norm = (rawCodeOrCategory || '').trim().toUpperCase();

    if (norm === 'CLS-UNK') {
        return {
            code: CLS_UNK_DEFAULT_METADATA.code,
            categoryCode: 'E2',
            categoryTitle: 'Phân lớp',
            defectTitle: 'Đối tượng chưa biết',
            icon: '🏷️',
            color: CVAT_PALETTE.issue,
            severity: CLS_UNK_DEFAULT_METADATA.severity,
            owner: CLS_UNK_DEFAULT_METADATA.owner,
            targetScope: CLS_UNK_DEFAULT_METADATA.targetScope,
            inspectionView: 'Camera + LiDAR',
        };
    }

    if (norm === 'CLS-UNCL') {
        return {
            code: CLS_UNCL_DEFAULT_METADATA.code,
            categoryCode: 'E2',
            categoryTitle: 'Phân lớp / Thuộc tính',
            defectTitle: 'Chưa rõ lớp / thuộc tính',
            icon: '❓',
            color: CVAT_PALETTE.info,
            severity: CLS_UNCL_DEFAULT_METADATA.severity,
            owner: CLS_UNCL_DEFAULT_METADATA.owner,
            targetScope: CLS_UNCL_DEFAULT_METADATA.targetScope,
            inspectionView: 'Camera + LiDAR',
        };
    }

    const canonicalNorm = VANOHUB_CODE_ALIASES[norm] || norm;
    for (const cat of DOMAIN_DEFECT_CATEGORIES) {
        for (const def of cat.defects) {
            if (def.code.toUpperCase() === norm || def.code.toUpperCase() === canonicalNorm) {
                const mappedPrimary = cat.primaryCode;
                const targetScope = def.code.toUpperCase() === 'EXI-MISS' ?
                    'point_cloud' :
                    (def.trackOnly || cat.id === 'TRACKING' ? 'track' : 'object');
                return {
                    code: norm,
                    categoryCode: mappedPrimary,
                    categoryTitle: cat.name.split(' (')[0],
                    defectTitle: def.label,
                    icon: cat.icon,
                    color: cat.color,
                    severity: def.severity,
                    owner: 'annotator',
                    targetScope,
                    inspectionView: def.inspectionView,
                };
            }
        }
    }

    if (norm.startsWith('FMT-')) {
        return {
            code: norm,
            categoryCode: 'E5',
            categoryTitle: 'Hệ thống',
            defectTitle: 'Tạm giữ dữ liệu quy trình',
            icon: '⚠️',
            color: CVAT_PALETTE.danger,
            owner: 'pipeline',
            targetScope: 'object',
        };
    }

    const primary = mapToPrimaryCategory(norm);
    const catObj = SIMPLIFIED_ERROR_CATEGORIES.find((c) => c.code === primary);
    if (catObj) {
        return {
            code: norm || primary,
            categoryCode: primary,
            categoryTitle: catObj.domainTitle || catObj.name,
            defectTitle: PLAIN_TITLES_BY_CODE[norm] || catObj.name,
            icon: catObj.icon || '⚠️',
            color: catObj.color || CVAT_PALETTE.issue,
            owner: 'annotator',
            targetScope: primary === 'E6' ? 'track' : 'object',
            inspectionView: catObj.inspectionView,
        };
    }

    return {
        code: norm,
        categoryCode: 'E5',
        categoryTitle: 'Quy tắc & Logic',
        defectTitle: norm || 'Lỗi gán nhãn',
        icon: '⚠️',
        color: CVAT_PALETTE.danger,
        owner: 'annotator',
        targetScope: 'object',
    };
}

export interface ParsedIssueMessage {
    code: string;
    categoryCode: string;
    severity: string;
    verdict: 'fail' | 'edge';
    ref: string | null;
    defectTitle: string;
    categoryTitle: string;
    icon: string;
    color: string;
    displayNotes: string;
    params: Record<string, string>;
    owner?: string;
    targetScope?: string;
    inspectionView?: string;
    frameSpan?: [number, number];
}

function escapeRegExp(text: string): string {
    return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function parseIssueComment(message: string): ParsedIssueMessage {
    const msg = (message || '').trim();
    const match = msg.match(/^\[([A-Z0-9_-]+)\](?:\[([a-zA-Z]+)\])?(?:\[REF:([^\]]+)\])?\s*(.*)$/i);
    if (!match) {
        const badge = getDefectBadgeInfo('E5');
        const params = parseParamsTag(msg);
        const verdict = (params.verdict || '').trim().toLowerCase() === 'edge' ? 'edge' : 'fail';
        return {
            code: 'E5',
            categoryCode: 'E5',
            severity: 'minor',
            verdict,
            ref: null,
            defectTitle: 'Lỗi gán nhãn',
            categoryTitle: badge.categoryTitle,
            icon: badge.icon,
            color: badge.color,
            displayNotes: stripParamsTag(msg),
            params,
        };
    }

    const code = match[1].toUpperCase();
    const ref = match[3] || null;
    let rest = match[4] || '';

    const params = parseParamsTag(rest);
    rest = stripParamsTag(rest);

    let frameSpan: [number, number] | undefined;
    const spanMatch = rest.match(/\s*\[FRAMES:(\d+)-(\d+)\]/);
    if (spanMatch) {
        frameSpan = [Number(spanMatch[1]), Number(spanMatch[2])];
        rest = rest.replace(spanMatch[0], '').trim();
    }

    rest = rest.replace(/\[SCREENSHOT:[^\]]+\]/g, '').trim();

    const effectiveCode = (params.sub_code || code).trim().toUpperCase();
    const badge = getDefectBadgeInfo(effectiveCode);
    const defaultSev = badge.severity === 'minor' || badge.severity === 'critical' ? badge.severity : 'major';
    const severity = (match[2] || defaultSev).toLowerCase();
    const verdict = effectiveCode !== 'EXI-MISS' && (params.verdict || '').trim().toLowerCase() === 'edge' ?
        'edge' :
        'fail';

    const sep = '(?:\\s*[:—]|\\s+-\\s+|$)\\s*';
    const prefixPatterns = [
        new RegExp(`^${escapeRegExp(badge.defectTitle)}${sep}`, 'i'),
        new RegExp(`^${escapeRegExp(badge.categoryTitle)}${sep}`, 'i'),
        new RegExp(`^Missing \\/ Extra Object${sep}`, 'i'),
        new RegExp(`^Incorrect Geometry${sep}`, 'i'),
        new RegExp(`^Tracking Error${sep}`, 'i'),
        new RegExp(`^Incorrect Class${sep}`, 'i'),
        new RegExp(`^Incorrect Attribute \\/ Parameter${sep}`, 'i'),
        new RegExp(`^Rule \\/ Logic Violation${sep}`, 'i'),
        new RegExp(`^Collision \\/ Overlap${sep}`, 'i'),
    ];
    for (const pat of prefixPatterns) {
        rest = rest.replace(pat, '').trim();
    }

    return {
        code: effectiveCode,
        categoryCode: badge.categoryCode,
        severity,
        verdict,
        ref,
        defectTitle: badge.defectTitle,
        categoryTitle: badge.categoryTitle,
        icon: badge.icon,
        color: badge.color,
        displayNotes: rest || badge.defectTitle,
        params,
        owner: badge.owner,
        targetScope: badge.targetScope,
        inspectionView: badge.inspectionView,
        frameSpan,
    };
}

export function isEscalationIssue(
    parsed: ParsedIssueMessage,
    taxonomy?: IssueTaxonomy | null,
): boolean {
    const codeUpper = (parsed?.code || '').trim().toUpperCase();
    const subUpper = (parsed?.params?.sub_code || '').trim().toUpperCase();
    if (
        codeUpper === 'CLS-UNK' ||
        subUpper === 'CLS-UNK' ||
        codeUpper === 'CLS-UNCL' ||
        subUpper === 'CLS-UNCL'
    ) {
        return true;
    }
    const codes = taxonomy?.codes || [];
    if (codes.length > 0) {
        const entry = codes.find((c) => {
            const cUpper = (c.code || '').trim().toUpperCase();
            return cUpper === codeUpper || (subUpper !== '' && cUpper === subUpper);
        });
        if (entry && entry.owner === 'escalation') {
            return true;
        }
    }
    return parsed?.owner === 'escalation';
}

export function subDefectsForCategory(primaryCode: string, isTrack: boolean): SubDefectChoice[] {
    const upper = (primaryCode || '').trim().toUpperCase();
    const out: SubDefectChoice[] = [];
    for (const cat of DOMAIN_DEFECT_CATEGORIES) {
        for (const def of cat.defects) {
            if (def.code === 'EXI-MISS') continue;
            if (def.trackOnly && !isTrack) continue;
            if (cat.primaryCode === upper) {
                out.push(def);
            }
        }
    }
    return out;
}

export function defectChoicesForObject(
    codes: IssueTaxonomyCode[],
    { isTrack }: { isTrack: boolean },
): DefectChoice[] {
    return codes
        .filter((code) => code.owner === 'annotator')
        .filter((code) => code.code !== 'EXI-MISS')
        .filter((code) => isTrack || code.category !== 'TRK')
        .map((code) => ({
            code: code.code,
            text: code.name.replace(/_/g, ' '),
            severity: code.severity,
            category: code.category,
        }));
}

export function defectChoicesForPointCloud(codes: IssueTaxonomyCode[]): DefectChoice[] {
    return codes
        .filter((code) => code.owner === 'annotator' && code.code === 'EXI-MISS')
        .map((code) => ({
            code: code.code,
            text: code.name.replace(/_/g, ' '),
            severity: code.severity,
            category: code.category,
        }));
}

export function groupDefectChoices(choices: DefectChoice[]): DefectGroup[] {
    const groups: DefectGroup[] = [];
    for (const choice of choices) {
        const title = CATEGORY_TITLES[choice.category] ?? choice.category;
        let group = groups.find((g) => g.title === title);
        if (!group) {
            group = { title, choices: [] };
            groups.push(group);
        }
        group.choices.push(choice);
    }
    return groups;
}

export function defectIssueMessage(choice: DefectChoice): string {
    return `[${choice.code}] ${choice.text}`;
}

export interface PlainCuboidDefectAction {
    id: string;
    label: string;
    preferredCode: string;
    fallbackCode: string;
    defaultSeverity: 'minor' | 'major' | 'critical';
    trackOnly?: boolean;
    defaultNote: string;
}

export const PLAIN_CUBOID_DEFECT_ACTIONS: PlainCuboidDefectAction[] = [
    {
        id: 'wrong_class',
        label: 'Sai nhãn đối tượng',
        preferredCode: 'CLS-WRG',
        fallbackCode: 'E2',
        defaultSeverity: 'major',
        defaultNote: 'Gán sai loại đối tượng — kiểm tra & sửa trên toàn track',
    },
    {
        id: 'wrong_heading',
        label: 'Sai hướng đầu (GEO-HDG)',
        preferredCode: 'GEO-HDG',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai hướng đầu hộp — kiểm tra toàn bộ keyframe',
    },
    {
        id: 'pos_shift',
        label: 'Lệch vị trí (POS-SHIFT)',
        preferredCode: 'POS-SHIFT',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Tâm hộp lệch khỏi cụm điểm đối tượng — kiểm tra keyframe',
    },
    {
        id: 'dim_size',
        label: 'Sai kích thước hộp (DIM-SIZE)',
        preferredCode: 'DIM-SIZE',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai kích thước Dài-Rộng-Cao của hộp — kiểm tra keyframe',
    },
    {
        id: 'rot_yaw',
        label: 'Sai góc xoay (ROT-YAW)',
        preferredCode: 'ROT-YAW',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai góc xoay của hộp — kiểm tra keyframe',
    },
    {
        id: 'bnd_drift',
        label: 'Lệch biên (BND-DRIFT)',
        preferredCode: 'BND-DRIFT',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Biên hộp lệch hoặc không ôm sát cụm điểm — kiểm tra keyframe',
    },
    {
        id: 'extra_box',
        label: 'Gán thừa đối tượng (EXI-FP)',
        preferredCode: 'EXI-FP',
        fallbackCode: 'E4',
        defaultSeverity: 'minor',
        defaultNote: 'Vẽ dư hộp 3D/2D hoặc gán nhầm nhiễu LiDAR / nền — xóa đối tượng thừa',
    },
    {
        id: 'attr_error',
        label: 'Sai thuộc tính (ATR-WRG)',
        preferredCode: 'ATR-WRG',
        fallbackCode: 'E5',
        defaultSeverity: 'major',
        defaultNote: 'Chọn sai thuộc tính đối tượng — kiểm tra & sửa',
    },
    {
        id: 'occ_error',
        label: 'Sai cờ che khuất (OCC-WRG)',
        preferredCode: 'OCC-WRG',
        fallbackCode: 'E5',
        defaultSeverity: 'minor',
        defaultNote: 'Đánh sai cờ hoặc mức độ che khuất — kiểm tra & sửa',
    },
    {
        id: 'trk_idsw',
        label: 'Tráo đổi ID track (TRK-IDSW)',
        preferredCode: 'TRK-IDSW',
        fallbackCode: 'E6',
        defaultSeverity: 'major',
        trackOnly: true,
        defaultNote: 'Hai đối tượng bị tráo ID giữa các frame — sửa trên toàn track',
    },
    {
        id: 'trk_brk',
        label: 'Đứt đoạn track (TRK-BRK)',
        preferredCode: 'TRK-BRK',
        fallbackCode: 'E6',
        defaultSeverity: 'major',
        trackOnly: true,
        defaultNote: 'Một đối tượng bị đứt thành nhiều track rời — nối lại track',
    },
];

export function resolveServerDefectCode(
    preferredCode: string,
    fallbackCode: string,
    taxonomy?: IssueTaxonomy | null,
): { code: string; severity: 'minor' | 'major' | 'critical' } {
    const pref = preferredCode.trim().toUpperCase();
    const fb = fallbackCode.trim().toUpperCase();
    const codes = taxonomy?.codes || [];
    if (codes.length === 0) {
        const badge = getDefectBadgeInfo(pref);
        const sev = badge.severity === 'minor' || badge.severity === 'critical' ? badge.severity : 'major';
        return { code: pref, severity: sev };
    }
    const exact = codes.find((c) => c.code.trim().toUpperCase() === pref);
    if (exact) {
        const sev = exact.severity === 'minor' || exact.severity === 'critical' ? exact.severity : 'major';
        return { code: exact.code, severity: sev };
    }
    const primary = codes.find((c) => c.code.trim().toUpperCase() === fb);
    if (primary) {
        const sev = primary.severity === 'minor' || primary.severity === 'critical' ? primary.severity : 'major';
        return { code: primary.code, severity: sev };
    }
    const sameCategory = codes.find((c) => (
        mapToPrimaryCategory(c.code) === fb &&
        c.owner !== 'pipeline' &&
        (pref === 'CLS-UNK' || pref === 'CLS-UNCL' || c.owner !== 'escalation')
    ));
    if (sameCategory) {
        const sev = sameCategory.severity === 'minor' || sameCategory.severity === 'critical' ? sameCategory.severity : 'major';
        return { code: sameCategory.code, severity: sev };
    }
    return { code: pref, severity: 'major' };
}

export const PLAIN_TITLES_BY_CODE: Record<string, string> = {
    'EXI-MISS': 'Thiếu đối tượng',
    'EXI-FP': 'Gán thừa đối tượng',
    'EXI-EXTRA': 'Gán thừa đối tượng',
    'EXI-EXTR': 'Gán thừa đối tượng',
    'EXI-DUP': 'Hộp trùng lặp / Gộp nhầm',
    'EXI-DUPL': 'Hộp trùng lặp / Gộp nhầm',
    'CLS-WRG': 'Sai nhãn đối tượng',
    'CLS-LABEL': 'Sai nhãn đối tượng',
    'CLS-UNK': 'Đối tượng chưa biết',
    'CLS-UNCL': 'Chưa rõ lớp / thuộc tính',
    'CLS-WRNG': 'Sai nhãn đối tượng',
    'CLS-SUB': 'Sai nhãn đối tượng',
    'GEO-HDG': 'Sai hướng đầu',
    'GEO-HEAD': 'Sai hướng đầu',
    'POS-SHIFT': 'Lệch vị trí hộp',
    'GEO-POS': 'Lệch vị trí hộp',
    'GEO-GND': 'Chạm mặt đất (Z)',
    'DIM-SIZE': 'Sai kích thước hộp',
    'GEO-SIZE': 'Sai kích thước hộp',
    'ROT-YAW': 'Sai góc xoay',
    'GEO-YAW': 'Sai góc xoay',
    'GEO-TILT': 'Nghiêng Pitch / Roll',
    'BND-DRIFT': 'Lệch biên hộp',
    'GEO-FIT': 'Lệch biên hộp',
    'ATR-WRG': 'Sai thuộc tính',
    'OCC-WRG': 'Sai cờ che khuất',
    'CLS-ATTR': 'Sai thuộc tính',
    'ATT-MISS': 'Thiếu thuộc tính',
    'ATT-VAL': 'Sai thuộc tính',
    'TRK-IDSW': 'Tráo đổi ID (ID Switch)',
    'TRK-SWCH': 'Tráo đổi ID (ID Switch)',
    'TRK-BRK': 'Đứt đoạn track',
    'TRK-FRAG': 'Đứt đoạn track',
    'TRK-JUMP': 'Nhảy vị trí / vận tốc',
    'TRK-SIZE': 'Trôi kích thước dọc track',
    'TRK-SCALE': 'Trôi kích thước dọc track',
    'TRK-CLS': 'Đổi phân lớp giữa track',
    'TRK-YAW': 'Lệch góc hướng dọc track',
    'TRK-ATTR': 'Sai thuộc tính dọc track',
    'LOG-REL': 'Va chạm / Xuyên thấu hộp',
    'LOG-RULE': 'Vi phạm quy tắc ngữ cảnh',
    E1: 'Thiếu đối tượng',
    E2: 'Sai nhãn & đối tượng mơ hồ',
    E3: 'Sai hình học & hướng hộp 3D',
    E4: 'Gán thừa đối tượng',
    E5: 'Sai thuộc tính & che khuất',
    E6: 'Lỗi nối track qua các frame',
};

export function plainTitleForIssue(
    parsed: Pick<ParsedIssueMessage, 'code' | 'categoryCode' | 'defectTitle'> & {
        params?: Record<string, string>;
    },
): string {
    const upper = (parsed.code || '').trim().toUpperCase();
    const subUpper = (parsed.params?.sub_code || '').trim().toUpperCase();
    const effectiveCode = subUpper === 'CLS-UNCL' || subUpper === 'EXI-MISS' ? subUpper : upper;

    if (effectiveCode.startsWith('FMT-')) {
        return 'Tạm giữ dữ liệu quy trình';
    }
    if (effectiveCode === 'CLS-UNCL') {
        const aspect = (parsed.params?.unclear_aspect || '').trim().toLowerCase();
        if (aspect === 'class') return 'Chưa rõ phân lớp';
        if (aspect === 'attribute') return 'Chưa rõ thuộc tính';
        return 'Chưa rõ lớp / thuộc tính';
    }
    if (effectiveCode === 'EXI-MISS') {
        const vis = (parsed.params?.visibility || '').trim().toLowerCase();
        if (vis === 'context_image') return 'Thiếu đối tượng (Ảnh ngữ cảnh)';
        if (vis === 'lidar') return 'Thiếu đối tượng (LiDAR)';
        if (vis === 'both') return 'Thiếu đối tượng (Ảnh + LiDAR)';
        return 'Thiếu đối tượng';
    }
    if (PLAIN_TITLES_BY_CODE[effectiveCode]) {
        return PLAIN_TITLES_BY_CODE[effectiveCode];
    }
    const catUpper = (parsed.categoryCode || '').trim().toUpperCase();
    if (PLAIN_TITLES_BY_CODE[catUpper]) {
        return PLAIN_TITLES_BY_CODE[catUpper];
    }
    return parsed.defectTitle || 'Lỗi gán nhãn';
}

export function formatIssueFrameLabel(input: {
    frameNumber: number;
    frameStart?: number | null;
    frameEnd?: number | null;
}): string {
    if (input.frameStart != null && input.frameEnd != null) {
        if (input.frameStart === input.frameEnd) return `Frame #${input.frameStart}`;
        return `Frame #${input.frameStart}–${input.frameEnd} (tại #${input.frameNumber})`;
    }
    return `Frame #${input.frameNumber}`;
}

export function formatIssueObjectLabel(input: {
    trackId?: number | null;
    shapeId?: number | null;
}): string | null {
    if (input.trackId != null) return `Track #${input.trackId}`;
    if (input.shapeId != null) return `Shape #${input.shapeId}`;
    return null;
}
