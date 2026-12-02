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
        id: 'GEOMETRY',
        primaryCode: 'E3',
        name: 'Hình học',
        icon: '📐',
        color: CVAT_PALETTE.issue,
        inspectionViews: 'Trên · Cạnh · Trước',
        description: '7 tham số: tâm XYZ, kích thước Dài-Rộng-Cao, hướng đầu xe, chạm đất Z',
        defects: [
            {
                code: 'GEO-HDG',
                label: 'Ngược hướng đầu xe 180°',
                name: 'Ngược hướng đầu xe 180°',
                description: 'Mũi tên ngược 180° so với hướng đầu xe',
                inspectionView: 'Chiếu bằng',
                severity: 'major',
            },
            {
                code: 'GEO-POS',
                label: 'Lệch tâm hộp (XYZ)',
                name: 'Lệch tâm hộp (XYZ)',
                description: 'Tâm hộp lệch khỏi tâm cụm điểm vật thể',
                inspectionView: 'Chiếu bằng / Cạnh',
                severity: 'major',
            },
            {
                code: 'GEO-SIZE',
                label: 'Sai kích thước (Dài-Rộng-Cao)',
                name: 'Sai kích thước (Dài-Rộng-Cao)',
                description: 'Kích thước hộp quá to hoặc quá nhỏ so với vật thể',
                inspectionView: 'Chiếu bằng / Cạnh / Trước',
                severity: 'major',
            },
            {
                code: 'GEO-GND',
                label: 'Chạm mặt đất (Z)',
                name: 'Chạm mặt đất (Z)',
                description: 'Đáy hộp không chạm đất: vật thể lơ lửng hoặc xuyên mặt đường',
                inspectionView: 'Chiếu cạnh / Trước',
                severity: 'major',
            },
            {
                code: 'GEO-YAW',
                label: 'Lệch góc hướng (Yaw)',
                name: 'Lệch góc hướng (Yaw)',
                description: 'Hướng quay lệch góc nhỏ so với cụm điểm vật thể',
                inspectionView: 'Chiếu bằng',
                severity: 'minor',
            },
            {
                code: 'GEO-TILT',
                label: 'Nghiêng Pitch / Roll',
                name: 'Nghiêng Pitch / Roll',
                description: 'Hộp nghiêng quá góc mặt đường cho phép (Pitch / Roll)',
                inspectionView: 'Chiếu cạnh / Trước',
                severity: 'minor',
            },
            {
                code: 'GEO-FIT',
                label: 'Độ ôm sát cụm điểm',
                name: 'Độ ôm sát cụm điểm',
                description: 'Đường bao không ôm sát cụm điểm vật thể',
                inspectionView: 'Mọi góc nhìn',
                severity: 'minor',
            },
        ],
    },
    {
        id: 'TRACKING',
        primaryCode: 'E6',
        name: 'Theo vết',
        icon: '🔗',
        color: CVAT_PALETTE.primary,
        inspectionViews: 'Toàn chuỗi frame',
        description: 'Lỗi theo vết qua thời gian: tráo ID, đứt đoạn track, nhảy vị trí, co giãn kích thước',
        defects: [
            {
                code: 'TRK-IDSW',
                label: 'Tráo đổi ID (ID Switch)',
                name: 'Tráo đổi ID',
                description: 'Hai track cắt nhau hoặc đổi ID cho nhau khi đi sát',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-FRAG',
                label: 'Đứt đoạn track',
                name: 'Đứt đoạn track',
                description: 'Cùng một xe bị gán 2 ID nối tiếp sau đoạn bị che khuất',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-JUMP',
                label: 'Nhảy vị trí / vận tốc',
                name: 'Nhảy vị trí / vận tốc',
                description: 'Vị trí nhảy vọt, vận tốc tức thời không hợp lý giữa 2 frame',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-SIZE',
                label: 'Trôi kích thước dọc track',
                name: 'Trôi kích thước dọc track',
                description: 'Dài, Rộng, Cao thay đổi dần qua các frame dù là vật rắn',
                inspectionView: 'Chuỗi frame',
                severity: 'minor',
                trackOnly: true,
            },
            {
                code: 'TRK-CLS',
                label: 'Đổi phân lớp giữa track',
                name: 'Đổi phân lớp giữa track',
                description: 'Phân lớp bị thay đổi giữa các frame của cùng 1 track',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
        ],
    },
    {
        id: 'EXISTENCE',
        primaryCode: 'E1',
        name: 'Tồn tại',
        icon: '📦',
        color: CVAT_PALETTE.conflict,
        inspectionViews: 'Mọi góc nhìn · Chiếu bằng',
        description: 'Bỏ sót vật thể, hộp ma / vẽ thừa, hoặc hai hộp trùng lặp',
        defects: [
            {
                code: 'EXI-EXTRA',
                label: 'Hộp ma / Vẽ thừa',
                name: 'Hộp ma / Vẽ thừa',
                description: 'Vẽ hộp 3D trên nhiễu hoặc không có vật thể thực',
                inspectionView: 'Mọi góc nhìn',
                severity: 'major',
            },
            {
                code: 'EXI-DUP',
                label: 'Hộp trùng lặp / Gộp nhầm',
                name: 'Hộp trùng lặp / Gộp nhầm',
                description: 'Hai hộp đè lên cùng 1 vật hoặc 2 vật bị gộp vào 1 hộp',
                inspectionView: 'Mọi góc nhìn',
                severity: 'major',
            },
            {
                code: 'EXI-MISS',
                label: 'Thiếu hộp 3D (Bỏ sót)',
                name: 'Bỏ sót vật thể',
                description: 'Cụm điểm trên đám mây điểm bị bỏ sót chưa gán hộp',
                inspectionView: 'Chiếu bằng',
                severity: 'major',
            },
        ],
    },
    {
        id: 'CLASS',
        primaryCode: 'E2',
        name: 'Phân lớp & Thuộc tính',
        icon: '🏷️',
        color: CVAT_PALETTE.info,
        inspectionViews: 'Camera + LiDAR',
        description: 'Phân lớp đối tượng & thuộc tính',
        defects: [
            {
                code: 'CLS-LABEL',
                label: 'Sai phân lớp',
                name: 'Sai phân lớp',
                description: 'Nhầm lẫn giữa các lớp đối tượng',
                inspectionView: 'Camera + LiDAR',
                severity: 'major',
            },
            {
                code: 'CLS-ATTR',
                label: 'Sai thuộc tính',
                name: 'Sai thuộc tính',
                description: 'Sai trạng thái chuyển động hoặc thuộc tính đặc thù',
                inspectionView: 'Ảnh Camera',
                severity: 'minor',
            },
        ],
    },
    {
        id: 'LOGIC',
        primaryCode: 'E5',
        name: 'Quy tắc & Logic',
        icon: '⚠️',
        color: CVAT_PALETTE.danger,
        inspectionViews: 'Ngữ cảnh 3D',
        description: 'Ràng buộc vật lý, va chạm, hoặc vi phạm ngữ cảnh giao thông',
        defects: [
            {
                code: 'LOG-REL',
                label: 'Va chạm / Xuyên thấu hộp',
                name: 'Xuyên thấu / Va chạm',
                description: 'Vật thể xuyên thấu nhau hoặc vi phạm không gian vật lý',
                inspectionView: 'Cảnh 3D',
                severity: 'major',
            },
            {
                code: 'LOG-RULE',
                label: 'Vi phạm quy tắc ngữ cảnh',
                name: 'Vi phạm quy tắc',
                description: 'Sai quy tắc giao thông hoặc quan hệ vật lý',
                inspectionView: 'Cảnh 3D',
                severity: 'major',
            },
        ],
    },
];

export const SIMPLIFIED_ERROR_CATEGORIES: SimplifiedErrorCategory[] = [
    {
        code: 'E1',
        name: 'Thiếu / Thừa đối tượng',
        description: 'Bỏ sót, trùng lặp hoặc hộp ma',
        domainTitle: 'Tồn tại',
        icon: '📦',
        color: CVAT_PALETTE.conflict,
        inspectionView: 'Mọi góc nhìn · Chiếu bằng',
    },
    {
        code: 'E2',
        name: 'Sai phân lớp',
        description: 'Sai lớp hoặc phân lớp con của đối tượng',
        domainTitle: 'Phân lớp',
        icon: '🏷️',
        color: CVAT_PALETTE.info,
        inspectionView: 'Camera + LiDAR',
    },
    {
        code: 'E3',
        name: 'Sai hình học 3D',
        description: 'Vị trí XYZ, kích thước Dài-Rộng-Cao, hướng Yaw, chạm đất, độ nghiêng',
        domainTitle: 'Hình học',
        icon: '📐',
        color: CVAT_PALETTE.issue,
        inspectionView: 'Trên · Cạnh · Trước',
    },
    {
        code: 'E4',
        name: 'Sai thuộc tính',
        description: 'Thiếu hoặc sai giá trị thuộc tính đối tượng',
        domainTitle: 'Thuộc tính',
        icon: '⚙️',
        color: CVAT_PALETTE.info,
        inspectionView: 'Ảnh Camera',
    },
    {
        code: 'E5',
        name: 'Vi phạm logic / quy tắc',
        description: 'Mâu thuẫn giữa phân lớp, kích thước, thuộc tính hoặc ngữ cảnh',
        domainTitle: 'Logic',
        icon: '⚠️',
        color: CVAT_PALETTE.danger,
        inspectionView: 'Ngữ cảnh 3D',
    },
    {
        code: 'E6',
        name: 'Lỗi theo vết (Tracking)',
        description: 'Sai ID, tráo ID, nhảy vị trí hoặc kích thước không nhất quán dọc track',
        domainTitle: 'Theo vết',
        icon: '🔗',
        color: CVAT_PALETTE.primary,
        inspectionView: 'Toàn chuỗi frame',
    },
];

export const VANOHUB_CODE_ALIASES: Readonly<Record<string, string>> = Object.freeze({
    'EXI-FP': 'EXI-EXTRA',
    'CLS-WRG': 'CLS-LABEL',
    'POS-SHIFT': 'GEO-POS',
    'DIM-SIZE': 'GEO-SIZE',
    'ROT-YAW': 'GEO-YAW',
    'BND-DRIFT': 'GEO-FIT',
    'ATR-WRG': 'CLS-ATTR',
    'OCC-WRG': 'CLS-ATTR',
    'TRK-BRK': 'TRK-FRAG',
});

export function mapToPrimaryCategory(code: string): string {
    const upper = (code || '').toUpperCase().trim();
    if (/^E[1-6]$/.test(upper)) return upper;
    const mapping: Record<string, string> = {
        'EXI-MISS': 'E1',
        'EXI-EXTRA': 'E1',
        'EXI-EXTR': 'E1',
        'EXI-FP': 'E1',
        'EXI-DUP': 'E1',
        'EXI-DUPL': 'E1',
        'CLS-LABEL': 'E2',
        'CLS-WRG': 'E2',
        'CLS-UNK': 'E2',
        'CLS-UNCL': 'E2',
        'CLS-WRNG': 'E2',
        'CLS-SUB': 'E2',
        'CLS-ATTR': 'E4',
        'ATR-WRG': 'E4',
        'OCC-WRG': 'E4',
        'GEO-POS': 'E3',
        'POS-SHIFT': 'E3',
        'GEO-HDG': 'E3',
        'GEO-HEAD': 'E3',
        'GEO-SIZE': 'E3',
        'DIM-SIZE': 'E3',
        'GEO-GND': 'E3',
        'GEO-YAW': 'E3',
        'ROT-YAW': 'E3',
        'GEO-TILT': 'E3',
        'GEO-FIT': 'E3',
        'BND-DRIFT': 'E3',
        'ATT-MISS': 'E4',
        'ATT-VAL': 'E4',
        'LOG-REL': 'E5',
        'LOG-RULE': 'E5',
        'TRK-IDSW': 'E6',
        'TRK-SWCH': 'E6',
        'TRK-FRAG': 'E6',
        'TRK-BRK': 'E6',
        'TRK-SIZE': 'E6',
        'TRK-SCALE': 'E6',
        'TRK-YAW': 'E6',
        'TRK-JUMP': 'E6',
        'TRK-CLS': 'E6',
        'TRK-ATTR': 'E6',
    };
    if (mapping[upper]) return mapping[upper];
    if (upper.startsWith('EXI-') || upper.startsWith('BDD_MISSED') || upper.startsWith('BDD_DUPLICATE')) return 'E1';
    if (upper.startsWith('CLS-ATTR') || upper.startsWith('ATR-') || upper.startsWith('OCC-') || upper.startsWith('DMS_OCC')) return 'E4';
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
                const mappedPrimary = def.code.toUpperCase() === 'CLS-ATTR' ? 'E4' : cat.primaryCode;
                const targetScope = def.code.toUpperCase() === 'EXI-MISS' ?
                    'point_cloud' :
                    (def.trackOnly || cat.id === 'TRACKING' ? 'track' : 'object');
                return {
                    code: norm,
                    categoryCode: mappedPrimary,
                    categoryTitle: mappedPrimary === 'E4' ? 'Thuộc tính' : cat.name.split(' (')[0],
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
            defectTitle: catObj.name,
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
        return {
            code: 'E5',
            categoryCode: 'E5',
            severity: 'major',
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
    const severity = (match[2] || 'major').toLowerCase();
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
            const mapped = def.code === 'CLS-ATTR' ? 'E4' : cat.primaryCode;
            if (mapped === upper) {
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
        id: 'extra_box',
        label: 'Hộp ma / Vẽ thừa',
        preferredCode: 'EXI-EXTRA',
        fallbackCode: 'E1',
        defaultSeverity: 'major',
        defaultNote: 'Hộp ma hoặc vẽ thừa — kiểm tra & xóa trên toàn track',
    },
    {
        id: 'wrong_class',
        label: 'Sai phân lớp',
        preferredCode: 'CLS-LABEL',
        fallbackCode: 'E2',
        defaultSeverity: 'major',
        defaultNote: 'Sai phân lớp đối tượng — kiểm tra & sửa trên toàn track',
    },
    {
        id: 'bad_fit',
        label: 'Sai kích thước / Độ ôm hộp',
        preferredCode: 'GEO-SIZE',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai độ ôm hộp, kích thước hoặc cao độ mặt đất — kiểm tra toàn bộ keyframe',
    },
    {
        id: 'wrong_heading',
        label: 'Ngược / Lệch hướng đầu xe',
        preferredCode: 'GEO-HDG',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai hướng đầu xe / góc quay — kiểm tra toàn bộ keyframe',
    },
    {
        id: 'attr_error',
        label: 'Sai thuộc tính',
        preferredCode: 'CLS-ATTR',
        fallbackCode: 'E4',
        defaultSeverity: 'major',
        defaultNote: 'Sai thuộc tính đối tượng — kiểm tra & sửa trên toàn track',
    },
    {
        id: 'wrong_track',
        label: 'Sai Track / Tráo ID',
        preferredCode: 'TRK-IDSW',
        fallbackCode: 'E6',
        defaultSeverity: 'major',
        trackOnly: true,
        defaultNote: 'Tráo ID, đứt đoạn track hoặc thiếu keyframe — sửa trên toàn track',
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
    'EXI-EXTRA': 'Hộp ma / Vẽ thừa',
    'EXI-EXTR': 'Hộp ma / Vẽ thừa',
    'EXI-DUP': 'Hộp trùng lặp / Gộp nhầm',
    'EXI-DUPL': 'Hộp trùng lặp / Gộp nhầm',
    'CLS-LABEL': 'Sai phân lớp',
    'CLS-UNK': 'Đối tượng chưa biết',
    'CLS-UNCL': 'Chưa rõ lớp / thuộc tính',
    'CLS-WRNG': 'Sai phân lớp',
    'CLS-SUB': 'Sai phân lớp',
    'CLS-ATTR': 'Sai thuộc tính',
    'ATT-MISS': 'Thiếu thuộc tính',
    'ATT-VAL': 'Sai thuộc tính',
    'GEO-SIZE': 'Sai kích thước (Dài-Rộng-Cao)',
    'GEO-FIT': 'Độ ôm sát cụm điểm',
    'GEO-POS': 'Lệch tâm hộp (XYZ)',
    'GEO-GND': 'Chạm mặt đất (Z)',
    'GEO-HDG': 'Ngược hướng đầu xe 180°',
    'GEO-HEAD': 'Ngược hướng đầu xe 180°',
    'GEO-YAW': 'Lệch góc hướng (Yaw)',
    'GEO-TILT': 'Nghiêng Pitch / Roll',
    'TRK-IDSW': 'Tráo đổi ID (ID Switch)',
    'TRK-SWCH': 'Tráo đổi ID (ID Switch)',
    'TRK-FRAG': 'Đứt đoạn track',
    'TRK-JUMP': 'Nhảy vị trí / vận tốc',
    'TRK-SIZE': 'Trôi kích thước dọc track',
    'TRK-SCALE': 'Trôi kích thước dọc track',
    'TRK-CLS': 'Đổi phân lớp giữa track',
    'TRK-YAW': 'Lệch góc hướng dọc track',
    'TRK-ATTR': 'Sai thuộc tính dọc track',
    'LOG-REL': 'Va chạm / Xuyên thấu hộp',
    'LOG-RULE': 'Vi phạm quy tắc ngữ cảnh',
    E1: 'Thiếu / Thừa hộp 3D',
    E2: 'Sai phân lớp',
    E3: 'Sai hình học / hướng hộp',
    E4: 'Sai thuộc tính',
    E5: 'Vi phạm quy tắc / xuyên thấu',
    E6: 'Lỗi theo vết / ID',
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
