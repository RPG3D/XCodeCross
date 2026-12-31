'use strict';
const fs = require('node:fs');
const path = require('node:path');

function expand(value, root) {
    const raw = value.replace(/\$\{workspaceFolder\}/g, () => root)
        .replace(/\$\{env:([^}]+)\}/g, (_, key) => {
            if (!process.env[key]) throw Error('未设置环境变量 ' + key);
            return process.env[key];
        });
    return path.resolve(root, raw);
}

function bundleFromIni(dir) {
    for (const file of ['Platforms/IOS/Config/IOSEngine.ini', 'Config/IOS/IOSEngine.ini', 'Config/DefaultEngine.ini']) {
        const ini = path.join(dir, file);
        if (!fs.existsSync(ini)) continue;
        let section = '', ios, xcode;
        for (const line of fs.readFileSync(ini, 'utf8').split(/\r?\n/)) {
            const header = line.trim().match(/^\[([^\]]+)\]/);
            if (header) section = header[1].toLowerCase();
            const value = line.match(/^\s*BundleIdentifier\s*=\s*"?([^";\s]+)/i)?.[1];
            if (!value) continue;
            if (section.endsWith('.xcodeprojectsettings')) xcode = value;
            if (!section || section.endsWith('.iosruntimesettings')) ios = value;
        }
        if (xcode || ios) return xcode || ios;
    }
}

// A UBT Game target can have a different name from its .uproject.
function executable(project, mode) {
    const dir = path.dirname(project);
    const target = path.parse(project).name;
    const ios = path.join(dir, 'Binaries', 'IOS');
    const name = mode === 'Development' ? target : target + '-IOS-' + mode;
    const conventional = path.join(ios, name);
    if (!fs.existsSync(ios)) return conventional;
    const matches = new Set();
    for (const file of fs.readdirSync(ios).filter(f => /\.target$/i.test(f))) {
        let r;
        try {
            r = JSON.parse(fs.readFileSync(path.join(ios,file),'utf8').replace(/^\uFEFF/,''));
        } catch { continue; } // A partial build may not have written a complete receipt.
        if (r?.Platform !== 'IOS' || r.Configuration !== mode ||
            (r.TargetType && r.TargetType !== 'Game') ||
            (r.Architecture && r.Architecture !== 'arm64') ||
            typeof r.Launch !== 'string') continue;
        if (r.Project && path.basename(r.Project.replaceAll('\\','/')).toLowerCase() !== path.basename(project).toLowerCase()) continue;
        const candidate = path.resolve(ios, r.Launch.replace(/^\$\(ProjectDir\)/i, () => dir));
        const relative = path.relative(ios, candidate);
        if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) continue;
        if (fs.statSync(candidate,{throwIfNoEntry:false})?.isFile()) matches.add(candidate);
    }
    if (matches.size === 1) return [...matches][0];
    if (matches.size > 1 && !matches.has(conventional)) {
        throw Error('发现多个 iOS Game 目标，请设置 iosNative.program。');
    }
    const bundled = path.join(ios,'Payload',name+'.app',name);
    if (!fs.existsSync(conventional) && fs.existsSync(bundled)) return bundled;
    return conventional;
}

function resolve(root, options, discovered = []) {
    const projects = options.project ? [expand(options.project, root)] : discovered;
    if (projects.length > 1 && !options.program) throw Error('发现多个项目，请选择一个 .uproject。');
    const project = projects.length === 1 ? projects[0] : undefined;
    if (project && (!/\.uproject$/i.test(project) || !fs.statSync(project,{throwIfNoEntry:false})?.isFile())) throw Error('项目不存在: ' + project);
    if (!project && !options.program) throw Error('请先选择 .uproject 或设置 iosNative.program。');
    const mode = options.configuration || 'Development';
    const program = options.program ? expand(options.program,root) : executable(project,mode);
    const bundleId = options.bundleId || (project && bundleFromIni(path.dirname(project))
        ?.replace(/\[PROJECT_NAME\]/gi, () => path.parse(project).name.replaceAll('_','')));
    const dsym = options.dsym ? expand(options.dsym,root) :
        (fs.existsSync(program+'.dSYM') ? program+'.dSYM' : undefined);
    const sourceMap = Object.fromEntries(Object.entries(options.sourceMap || {}).map(([k,v])=>[k,expand(v,root)]));
    return {project,program,dsym,bundleId,sourceMap,configuration:mode,
        frameworks:options.frameworks && expand(options.frameworks,root),
        deviceSupport:options.deviceSupport && expand(options.deviceSupport,root)};
}
module.exports = {resolve};
