// Tests for structured defect parameter tag formatting, parsing, sanitization, and frame spans.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
    parseParamsTag,
    stripParamsTag,
    formatParamsTag,
    formatFramesTag,
    sanitizeParamToken,
} = require(path.join(__dirname, '.build/utils/issue-params.cjs'));

test('formatParamsTag and parseParamsTag round-trip and sanitize unsafe tokens', () => {
    const tag = formatParamsTag({
        class: 'vehicle',
        L: '22.40m',
        'prior=L': '[1.5;20.0]m',
        empty: '',
        skip: null,
    });
    assert.ok(tag.startsWith(' [PARAMS:'));
    assert.ok(!tag.slice(9, -1).includes('['));
    assert.ok(!tag.slice(9, -1).includes(']'));

    const parsed = parseParamsTag(`Dimensions out of bounds${tag}`);
    assert.equal(parsed.class, 'vehicle');
    assert.equal(parsed.L, '22.40m');
    assert.equal(parsed.prior_L, '1.5 20.0 m');
    assert.equal(stripParamsTag(`Dimensions out of bounds${tag}`), 'Dimensions out of bounds');
});

test('sanitizeParamToken cleans keys and values correctly', () => {
    assert.equal(sanitizeParamToken('valid_key', true), 'valid_key');
    assert.equal(sanitizeParamToken('key=with=equals', true), 'key_with_equals');
    assert.equal(sanitizeParamToken('[brackets;and;semi]', false), 'brackets and semi');
    assert.equal(sanitizeParamToken(12.34567, false), '12.3457');
    assert.equal(sanitizeParamToken(true, false), 'true');
    assert.equal(sanitizeParamToken(null, false), '');
    assert.equal(sanitizeParamToken(undefined, false), '');
});

test('formatFramesTag formats valid integer frame spans and ignores invalid inputs', () => {
    assert.equal(formatFramesTag([0, 1, 2, 3, 4]), ' [FRAMES:0-4]');
    assert.equal(formatFramesTag([10, 5, 20]), ' [FRAMES:5-20]');
    assert.equal(formatFramesTag([7]), ' [FRAMES:7-7]');
    assert.equal(formatFramesTag([]), '');
    assert.equal(formatFramesTag(null), '');
    assert.equal(formatFramesTag(undefined), '');
});

test('parseParamsTag handles multiple tags and empty messages cleanly', () => {
    assert.deepEqual(parseParamsTag(''), {});
    assert.deepEqual(parseParamsTag('Plain message with no tags'), {});

    const msg = 'Issue comment [PARAMS:code=CLS-UNK;sub=car] and extra [PARAMS:conf=high]';
    const parsed = parseParamsTag(msg);
    assert.equal(parsed.code, 'CLS-UNK');
    assert.equal(parsed.sub, 'car');
    assert.equal(parsed.conf, 'high');
});
