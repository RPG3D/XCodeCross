'use strict';

const fs = require('node:fs');
const path = require('node:path');

function hasBridge(root) {
    if (!root || !path.isAbsolute(root)) return false;
    const pkg = path.join(root, 'tools', 'xcross-deploy', 'xcross_device');
    return ['lldb_bridge', 'session', 'native_lldb', 'debug_package', 'debug_build']
        .every(name => fs.existsSync(path.join(pkg, name + '.py')));
}

function findCheckout(explicit, workspace, toolDir, extension) {
    if (explicit) {
        if (!hasBridge(explicit)) {
            throw Error('XCodeCross 路径无效或缺少 Python 调试模块: ' + explicit);
        }
        return path.normalize(explicit);
    }

    // A development host should test this checkout's bridge even when a
    // different installed checkout is recorded in the per-user locator.
    const checkout = path.resolve(extension, '..', '..');
    if (path.basename(path.dirname(extension)) === 'extensions' && hasBridge(checkout)) {
        return checkout;
    }
    const locator = path.join(toolDir, 'xcross-root.txt');
    const saved = fs.existsSync(locator) && fs.readFileSync(locator, 'utf8').trim();
    const candidates = [saved, workspace,
        ...[1, 2, 3].map(n => path.resolve(workspace, '../'.repeat(n), 'XCodeCross'))];
    const selected = candidates.find(hasBridge);
    if (!selected) throw Error('请在用户设置中指定 iosNative.xcrossRoot。');
    return selected;
}

module.exports = {findCheckout};
