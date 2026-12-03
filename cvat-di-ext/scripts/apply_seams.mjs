#!/usr/bin/env node
/**
 * Deterministic zero-dependency unified-diff applier for CVAT thin seams.
 * Works both on the host and inside minimal Node build containers (without `git` or `patch`).
 *
 * Usage:
 *   node scripts/apply_seams.mjs apply   [--cvat-dir=../cvat-base] [--patches-dir=./patches]
 *   node scripts/apply_seams.mjs reverse [--cvat-dir=../cvat-base] [--patches-dir=./patches]
 *   node scripts/apply_seams.mjs check   [--cvat-dir=../cvat-base] [--patches-dir=./patches]
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const extRoot = path.resolve(__dirname, '..');

const mode = process.argv[2] || 'apply';
if (!['apply', 'reverse', 'check'].includes(mode)) {
    console.error(`Usage: node apply_seams.mjs <apply|reverse|check> [--cvat-dir=...] [--patches-dir=...]`);
    process.exit(1);
}

function getArg(flag, fallback) {
    const found = process.argv.find((a) => a.startsWith(`${flag}=`));
    return path.resolve(found ? found.slice(flag.length + 1) : fallback);
}

const defaultCvatDir = fs.existsSync(path.join(extRoot, '..', 'cvat-base')) ?
    path.join(extRoot, '..', 'cvat-base') :
    path.join(extRoot, '..', '..', 'cvat-base');
const cvatDir = getArg('--cvat-dir', process.env.CVAT_DIR || defaultCvatDir);
const patchesDir = getArg('--patches-dir', path.join(extRoot, 'patches'));

function parsePatchFile(content) {
    const lines = content.replace(/\r\n/g, '\n').split('\n');
    const fileDiffs = [];
    let current = null;
    let currentHunk = null;

    for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (line.startsWith('diff --git ')) {
            current = { oldPath: null, newPath: null, hunks: [] };
            fileDiffs.push(current);
            currentHunk = null;
        } else if (current && line.startsWith('--- ')) {
            const p = line.slice(4).trim();
            current.oldPath = p === '/dev/null' ? null : p.replace(/^a\//, '');
        } else if (current && line.startsWith('+++ ')) {
            const p = line.slice(4).trim();
            current.newPath = p === '/dev/null' ? null : p.replace(/^b\//, '');
        } else if (current && line.startsWith('@@ ')) {
            const m = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line);
            if (!m) throw new Error(`Malformed hunk header: ${line}`);
            currentHunk = {
                oldStart: Number(m[1]),
                oldLines: m[2] !== undefined ? Number(m[2]) : 1,
                newStart: Number(m[3]),
                newLines: m[4] !== undefined ? Number(m[4]) : 1,
                ops: [],
            };
            current.hunks.push(currentHunk);
        } else if (currentHunk && (line.startsWith(' ') || line.startsWith('+') || line.startsWith('-'))) {
            currentHunk.ops.push({ type: line[0], text: line.slice(1) });
        }
    }
    return fileDiffs;
}

function applyFileDiff(fileDiff, reverse, dryRun) {
    const srcRel = reverse ? fileDiff.newPath : fileDiff.oldPath;
    const dstRel = reverse ? fileDiff.oldPath : fileDiff.newPath;
    const targetRel = dstRel || srcRel;
    const targetAbs = path.join(cvatDir, targetRel);

    if (srcRel === null) {
        // Creating a brand-new file
        const outLines = [];
        for (const hunk of fileDiff.hunks) {
            for (const op of hunk.ops) {
                const effective = reverse ? (op.type === '+' ? '-' : op.type === '-' ? '+' : ' ') : op.type;
                if (effective === '+' || effective === ' ') outLines.push(op.text);
            }
        }
        if (!dryRun) {
            fs.mkdirSync(path.dirname(targetAbs), { recursive: true });
            fs.writeFileSync(targetAbs, `${outLines.join('\n')}\n`, 'utf8');
        }
        return targetRel;
    }

    if (dstRel === null) {
        if (!fs.existsSync(targetAbs)) {
            throw new Error(`Expected file to remove does not exist: ${targetAbs}`);
        }
        if (!dryRun) fs.unlinkSync(targetAbs);
        return targetRel;
    }

    if (!fs.existsSync(targetAbs)) {
        throw new Error(`Target file missing: ${targetAbs}`);
    }

    const raw = fs.readFileSync(targetAbs, 'utf8');
    const hadTrailingNewline = raw.endsWith('\n');
    const srcLines = raw.replace(/\r\n/g, '\n').split('\n');
    if (hadTrailingNewline) srcLines.pop();

    const out = [];
    let cursor = 0;

    for (const hunk of fileDiff.hunks) {
        const expectedStart = (reverse ? hunk.newStart : hunk.oldStart) - 1;
        // Locate exact match at expectedStart (or small offset if earlier hunks shifted lines)
        const expectedBefore = [];
        const producedAfter = [];
        for (const op of hunk.ops) {
            const effective = reverse ? (op.type === '+' ? '-' : op.type === '-' ? '+' : ' ') : op.type;
            if (effective === ' ' || effective === '-') expectedBefore.push(op.text);
            if (effective === ' ' || effective === '+') producedAfter.push(op.text);
        }

        let matchIdx = -1;
        for (let delta = 0; delta <= 50; delta += 1) {
            for (const candidate of [expectedStart + delta, expectedStart - delta]) {
                if (candidate < cursor || candidate + expectedBefore.length > srcLines.length) continue;
                let ok = true;
                for (let k = 0; k < expectedBefore.length; k += 1) {
                    if (srcLines[candidate + k] !== expectedBefore[k]) {
                        ok = false;
                        break;
                    }
                }
                if (ok) {
                    matchIdx = candidate;
                    break;
                }
            }
            if (matchIdx !== -1) break;
        }

        if (matchIdx === -1) {
            throw new Error(
                `Context mismatch in ${targetRel} around line ${expectedStart + 1} (mode=${mode})`,
            );
        }

        while (cursor < matchIdx) {
            out.push(srcLines[cursor]);
            cursor += 1;
        }
        out.push(...producedAfter);
        cursor += expectedBefore.length;
    }

    while (cursor < srcLines.length) {
        out.push(srcLines[cursor]);
        cursor += 1;
    }

    if (!dryRun) {
        fs.writeFileSync(targetAbs, `${out.join('\n')}${hadTrailingNewline ? '\n' : ''}`, 'utf8');
    }
    return targetRel;
}

const patchFiles = fs
    .readdirSync(patchesDir)
    .filter((f) => f.endsWith('.patch'))
    .sort();
if (mode === 'reverse') patchFiles.reverse();

const touched = [];
for (const pf of patchFiles) {
    const diffs = parsePatchFile(fs.readFileSync(path.join(patchesDir, pf), 'utf8'));
    if (mode === 'reverse') diffs.reverse();
    for (const d of diffs) {
        touched.push(applyFileDiff(d, mode === 'reverse', mode === 'check'));
    }
}

console.log(`[apply_seams] ${mode.toUpperCase()} OK (${touched.length} files across ${patchFiles.length} patches) -> ${cvatDir}`);
