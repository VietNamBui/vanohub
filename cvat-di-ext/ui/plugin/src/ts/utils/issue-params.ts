// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

const PARAMS_TAG_REGEX = /\[PARAMS:([^\]\r\n]+)\]/g;

export function sanitizeParamToken(val: unknown, isKey = false, maxLen = 80): string {
    if (val === null || val === undefined) return '';
    let raw = '';
    if (typeof val === 'boolean') {
        raw = val ? 'true' : 'false';
    } else if (typeof val === 'number') {
        raw = Number.isFinite(val) ? String(Number(val.toFixed(4))) : String(val);
    } else {
        raw = String(val);
    }
    let cleaned = raw.replace(/[\[\];\r\n]+/g, ' ').trim();
    if (isKey) {
        cleaned = cleaned.replace(/=/g, '_').replace(/[^a-zA-Z0-9_.-]/g, '_').replace(/^_+|_+$/g, '');
    } else {
        cleaned = cleaned.replace(/=/g, ':');
    }
    return cleaned.slice(0, maxLen);
}

export function parseParamsTag(message: string): Record<string, string> {
    if (!message) return {};
    const out: Record<string, string> = {};
    const re = new RegExp(PARAMS_TAG_REGEX.source, 'g');
    let match = re.exec(message);
    while (match !== null) {
        const payload = (match[1] || '').trim();
        for (const token of payload.split(';')) {
            const idx = token.indexOf('=');
            if (idx > 0) {
                const k = token.slice(0, idx).trim();
                const v = token.slice(idx + 1).trim();
                if (k && v) out[k] = v;
            }
        }
        match = re.exec(message);
    }
    return out;
}

export function stripParamsTag(message: string): string {
    if (!message) return '';
    return message.replace(PARAMS_TAG_REGEX, '').replace(/\s{2,}/g, ' ').trim();
}

export function formatParamsTag(
    params?: Record<string, string | number | boolean | null | undefined>,
): string {
    if (!params) return '';
    const pairs: string[] = [];
    for (const [rawK, rawV] of Object.entries(params)) {
        if (rawV === null || rawV === undefined || rawV === '') continue;
        const k = sanitizeParamToken(rawK, true, 36);
        const v = sanitizeParamToken(rawV, false, 80);
        if (k && v) pairs.push(`${k}=${v}`);
    }
    return pairs.length > 0 ? ` [PARAMS:${pairs.join(';')}]` : '';
}

export function formatFramesTag(frames?: number[] | null): string {
    if (!frames || frames.length === 0) return '';
    const valid = Array.from(new Set(frames.filter((f) => Number.isInteger(f)))).sort((a, b) => a - b);
    if (valid.length === 0) return '';
    return ` [FRAMES:${valid[0]}-${valid[valid.length - 1]}]`;
}
