'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {findCheckout} = require('../checkout');

const extension = path.resolve(__dirname, '..');
const repo = path.resolve(extension, '..', '..');

test('development host uses the containing checkout without a configured path', () => {
    assert.equal(findCheckout('', os.tmpdir(), os.tmpdir(), extension), repo);
});

test('VSIX can use an explicit path, but never silently ignores a broken override', () => {
    assert.equal(findCheckout(repo, os.tmpdir(), os.tmpdir(), os.tmpdir()), repo);
    assert.throws(() => findCheckout('invalid', repo, os.tmpdir(), extension), /XCodeCross/);
});

test('installed extension accepts a locator, including a stale locator with workspace fallback', t => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'ios-debug-'));
    const file = path.join(temp, 'xcross-root.txt');
    t.after(() => { fs.unlinkSync(file); fs.rmdirSync(temp); });
    fs.writeFileSync(file, repo + '\r\n');
    assert.equal(findCheckout(undefined, temp, temp, temp), repo);
    fs.writeFileSync(file, 'missing');
    assert.equal(findCheckout(undefined, repo, temp, temp), repo);
});
