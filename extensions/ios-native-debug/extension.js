'use strict';
const vscode = require('vscode');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {findCheckout} = require('./checkout');
const profiles = {unreal: require('./unreal')};
const type = 'ios-native';
const settings = () => vscode.workspace.getConfiguration('iosNative');
const activeFolder = () => (vscode.window.activeTextEditor && vscode.workspace.getWorkspaceFolder(vscode.window.activeTextEditor.document.uri))
    || vscode.workspace.workspaceFolders?.[0];
const script = name => path.join(__dirname,'adapter',name+'.py');

function tools(root) {
    if (!vscode.workspace.isTrusted) throw Error('请在受信任的工作区使用此扩展。');
    const cfg = settings(), local = process.env.LOCALAPPDATA;
    const ndks = path.join(process.env.ANDROID_HOME || path.join(local,'Android','Sdk'),'ndk');
    const candidates = fs.existsSync(ndks) ? fs.readdirSync(ndks).sort((a,b)=>b.localeCompare(a,'en',{numeric:true})) : [];
    const llvm = n => path.resolve(n,'toolchains','llvm','prebuilt','windows-x86_64');
    const ndk = cfg.get('ndkRoot') || [...candidates.map(n=>path.join(ndks,n)),process.env.ANDROID_NDK_ROOT,process.env.ANDROID_NDK_HOME]
        .find(n=>n && fs.existsSync(path.join(llvm(n),'python3','python.exe')));
    if (!ndk) throw Error('找不到带 LLDB 的 Android NDK，请设置 iosNative.ndkRoot。');
    const base = llvm(ndk);
    const toolDir = path.join(local,'iOSNativeDebug');
    const xcrossRoot = findCheckout(cfg.get('xcrossRoot') || process.env.XCROSS_ROOT,
        root, toolDir, __dirname);
    const python = cfg.get('python') || [path.join(toolDir,'venv','Scripts','python.exe'),
        path.join(xcrossRoot,'tools','xcross-deploy','.venv','Scripts','python.exe')].find(fs.existsSync) || 'python.exe';
    const host = path.join(base,'python3','python.exe');
    for (const file of [host,path.join(base,'bin','liblldb.dll')]) {
        if (!fs.existsSync(file)) throw Error('缺少 ' + file);
    }
    return {host, python, xcrossRoot, base};
}

// stdin carries JSON, never a shell command. Keep the USB helper separate from
// the LLDB interpreter, whose Python version is pinned by the NDK.
function run(exe, name, cfg, timeout=30000) {
    return new Promise((resolve,reject) => {
        const child=spawn(exe,['-I','-B','-u',script(name)],{windowsHide:true,stdio:'pipe'});
        let out='', err='';
        const timer=setTimeout(()=>{ child.kill();reject(Error('运行超时: '+name)); },timeout);
        child.stdout.setEncoding('utf8').on('data',s=>out+=s);
        child.stderr.setEncoding('utf8').on('data',s=>err=(err+s).slice(-1500));
        child.on('error',e=>{clearTimeout(timer);reject(e);});
        child.stdin.on('error',()=>{});
        child.stdin.end(JSON.stringify(cfg)+'\n');
        child.on('close',code=>{
            clearTimeout(timer);
            try {
                const result=JSON.parse(out.trim().split('\n').pop());
                if (result.error || code) reject(Error(result.error || err || '退出码 '+code));
                else resolve(result);
            } catch {reject(Error(err || '未收到有效响应，请检查 Python 和 XCodeCross 配置。'));}
        });
    });
}

function activate(context) {
    const add = item => context.subscriptions.push(item);
    const state=context.workspaceState;
    const log=vscode.window.createOutputChannel('iOS Native');
    const changed=new vscode.EventEmitter();
    add(log); add(changed);
    const refresh=()=>changed.fire(undefined);
    const folder=()=> {
        const f=activeFolder();
        if (!f) throw Error('请打开包含 Unreal 项目的文件夹。');
        return f;
    };
    const key=(name,f=folder())=>f.uri.toString()+':'+name;
    const get=(name,f)=>state.get(key(name,f));
    const put=async(name,value,f)=>{ await state.update(key(name,f),value); refresh(); };
    let devices=[], status='刷新以查找 USB 设备', check;
    const projectPattern = '**/*.[uU][pP][rR][oO][jJ][eE][cC][tT]';
    // Generated build trees can contain complete copies of a game's .uproject.
    const exclude = '**/{.git,.vs,.svn,Intermediate,Saved,Binaries,DerivedDataCache,node_modules,build,out}/**';
    const discoveries = new Map();
    function discover(f) {
        const id=f.uri.toString();
        if (!discoveries.has(id)) {
            const pattern=new vscode.RelativePattern(f,projectPattern);
            discoveries.set(id,vscode.workspace.findFiles(pattern,exclude).then(
                files=>files.map(file=>file.fsPath).sort(),
                err=>{discoveries.delete(id);throw err;}
            ));
        }
        return discoveries.get(id);
    }
    const invalidate=()=>{discoveries.clear();check=undefined;refresh();};
    const watcher=vscode.workspace.createFileSystemWatcher(projectPattern,false,true,false);
    add(watcher);add(watcher.onDidCreate(invalidate));add(watcher.onDidDelete(invalidate));
    async function selectProject(f) {
        const projects=await discover(f);
        let project;
        if (projects.length) {
            const picked=await vscode.window.showQuickPick([
                ...projects.map(file=>({label:path.basename(file),description:path.relative(f.uri.fsPath,file),file})),
                {label:'$(folder-opened) 浏览其他项目…'}
            ],{title:'选择 Unreal 项目',matchOnDescription:true});
            if (!picked) return;
            project=picked.file;
        }
        if (!project) {
            const items=await vscode.window.showOpenDialog({canSelectMany:false,defaultUri:f.uri,filters:{Unreal:['uproject']}});
            if (!items) return;
            project=items[0].fsPath;
        }
        check=undefined;
        await put('bundleId',undefined,f);
        await put('project',project,f);
        return project;
    }
    const config=async(f,overrides={},interactive=false)=>{
        const root=f.uri.fsPath, cfg=vscode.workspace.getConfiguration('iosNative',f.uri);
        const opts=Object.fromEntries(['engine','project','configuration','program','dsym','sourceMap','deviceSupport',
            'frameworks','bundleId','udid','stopOnEntry','launchArgs'].map(k=>[k, get(k,f) ?? cfg.get(k)]));
        // An explicit F5 target must not inherit a previously selected app or
        // symbol file from another project in the same workspace.
        if (overrides.project || overrides.program) {
            opts.project=opts.program=opts.dsym=opts.bundleId=undefined;
        } else if (overrides.udid && overrides.udid!==opts.udid) {
            opts.bundleId=cfg.get('bundleId');
        }
        Object.assign(opts,overrides);
        const profile=profiles[opts.engine || 'unreal'];
        if (!profile) throw Error('尚未支持该引擎。');
        const projects=opts.project || opts.program ? [] : await discover(f);
        if (interactive && projects.length>1) {
            opts.project=await selectProject(f);
            if (!opts.project) return;
            opts.bundleId=overrides.bundleId || cfg.get('bundleId');
        }
        return {...opts,...profile.resolve(root,opts,projects)};
    };
    const output = msg=>{log.appendLine(msg);log.show(true);};
    const notify = e=>{
        let msg=e.message;
        if (/usbmux|27015/i.test(msg)) msg='Apple 移动设备服务不可用。请检查 Apple Devices / iTunes 驱动和 USB 连接。\n'+msg;
        if (/pymobiledevice3/.test(msg)) msg+=' 请检查 iosNative.python 指向的虚拟环境。';
        output(msg); vscode.window.showErrorMessage(msg);
    };
    const progress=(title,fn)=>vscode.window.withProgress({location:vscode.ProgressLocation.Notification,title},fn);
    async function scan(f) {
        const t=tools(f.uri.fsPath);
        devices=[]; status='正在查找 USB 设备…'; refresh();
        try {
            devices=(await run(t.python,'bridge',{action:'devices',xcrossRoot:t.xcrossRoot})).devices;
            status=devices.length ? '已连接 '+devices.length+' 台' : '未检测到 USB 设备';
            return devices;
        } catch(e) { status='设备服务不可用，点击重试';throw e; }
        finally {refresh();}
    }
    async function pick(f,ask) {
        const list=await scan(f);
        if (!list.length) throw Error('请用 USB 连接 iPhone，解锁并信任此电脑。');
        const selected=ask || list.length>1 ? (await vscode.window.showQuickPick(list.map(d=>({
            label:d.name||d.product_type||'iPhone',description:'iOS '+(d.product_version||'?')+' · '+d.udid.slice(-8),
            detail:d.paired===false?'需要在手机上确认信任':undefined,id:d.udid
        })),{title:'选择 iOS 调试设备'}))?.id : list[0].udid;
        if (selected && selected!==get('udid',f)) { await put('udid',selected,f);await put('bundleId',undefined,f); }
        return selected;
    }
    async function pickApp(f,device) {
        const t=tools(f.uri.fsPath), udid=device||get('udid',f)||settings().get('udid')||await pick(f,false);
        if(!udid)return;
        const {apps}=await run(t.python,'bridge',{action:'apps',xcrossRoot:t.xcrossRoot,udid});
        const app=await vscode.window.showQuickPick(apps.map(a=>({label:a.name||a.bundle_id,description:a.bundle_id,
            detail:a.get_task_allow===false?'签名不允许调试':a.get_task_allow?'开发签名':'需要设备确认调试权限',app:a})),
            {title:'选择已安装的 iOS 应用',matchOnDescription:true});
        if(!app)return;
        if(app.app.get_task_allow===false)throw Error('请使用带 get-task-allow 的开发签名。');
        await put('bundleId',app.app.bundle_id,f);return app.app.bundle_id;
    }
    async function inspect(action, presetPoint) {
        const f=folder(), opts=await config(f,{},true);
        if (!opts) return;
        const t=tools(f.uri.fsPath);
        const editor=vscode.window.activeTextEditor;
        const atCursor=editor && ['cpp','c','objective-c','objective-cpp'].includes(editor.document.languageId);
        const point=action==='symbols'? undefined : presetPoint || await vscode.window.showInputBox({
            title:'离线验证源码断点或函数断点',
            value:atCursor ? editor.document.uri.fsPath+':'+(editor.selection.active.line+1) : 'FEngineLoop::Tick',
            prompt:'输入 本机源码路径:行号 或 C++ 函数名，无需设备'
        });
        if(action!=='symbols' && !point)return;
        check=undefined;refresh();
        const result=await progress(action==='symbols'?'正在生成 dSYM…':'正在用 LLDB 解析断点…',
            ()=>run(t.host,'inspect_target',{...opts,...t,action,point},action==='symbols'?600000:120000));
        check={...result,program:opts.program};refresh();
        output(JSON.stringify(result,null,2));
        vscode.window.showInformationMessage(result.message);
        return result;
    }
    const commands={
        refresh:()=>{invalidate();return scan(folder());},select:()=>pick(folder(),true),app:()=>pickApp(folder()),
        settings:()=>vscode.commands.executeCommand('workbench.action.openSettings','@ext:rpg3d.ios-native-debug'),
        check:()=>inspect('check'),symbols:()=>inspect('symbols'),
        cursor:async()=>{
            const editor=vscode.window.activeTextEditor;
            if(!editor || editor.document.uri.scheme!=='file') throw Error('请先打开本地 C/C++ 源文件。');
            return inspect('check',editor.document.uri.fsPath+':'+(editor.selection.active.line+1));
        },
        project:()=>selectProject(folder()),
        clear:async()=>{check=undefined;for (const k of ['project','bundleId','udid'])await put(k,undefined);},
        start:()=>start('launch'),attach:()=>start('attach')
    };
    function start(request) {
        return vscode.debug.startDebugging(folder(),{type,request,name:'iOS · Unreal '+(request==='attach'?'附加':'启动')});
    }
    for (const [name,fn] of Object.entries(commands)) add(vscode.commands.registerCommand('iosNative.'+name,async()=>{
        try {return await fn();}catch(e){notify(e);}
    }));
    function row(label,icon,cmd,description,tip) {
        const item=new vscode.TreeItem(label);
        item.iconPath=new vscode.ThemeIcon(icon);
        item.description=description;item.tooltip=tip||label;
        if(cmd)item.command={command:'iosNative.'+cmd,title:label};
        return item;
    }
    add(vscode.window.registerTreeDataProvider('iosNative.targets',{
        onDidChangeTreeData:changed.event, getTreeItem:i=>i,
        getChildren:async()=>{
            if(!activeFolder())return [row('请先打开项目文件夹','folder-opened')];
            const f=folder(),rows=[];
            try {
                const opt=await config(f);
                rows.push(row(opt.project?path.basename(opt.project):'自定义目标','folder-opened','project',opt.configuration,opt.project));
                rows.push(row(path.basename(opt.program),fs.existsSync(opt.program)?'file-binary':'warning','settings',
                    fs.existsSync(opt.program)?'arm64 目标':'主程序不存在',opt.program));
                rows.push(row(opt.bundleId||'选择应用','package','app','Bundle ID'));
                const id=opt.udid, d=devices.find(dev=>dev.udid===id);
                rows.push(row(d?.name||'选择 USB 设备','device-mobile','select',id?'…'+id.slice(-8)+' · '+status:status));
                const verified=check?.program===opt.program ? check : null;
                rows.push(row('离线验证断点','verified','check',verified?.locations?verified.locations+' 个位置':'',verified?.message));
                rows.push(row('生成 dSYM','symbol-file','symbols',opt.dsym?'已指定':'可选',opt.dsym));
            } catch(e) { rows.push(row('选择 Unreal 项目','folder-opened','project',e.message)); }
            return [...rows,row('启动或接管应用','debug-start','start'),row('仅附加到运行中的应用','plug','attach'),row('恢复项目默认值','discard','clear')];
        }
    }));
    add(vscode.workspace.onDidChangeConfiguration(e=>{if(e.affectsConfiguration('iosNative')){check=undefined;refresh();}}));
    add(vscode.window.onDidChangeActiveTextEditor(refresh));
    add(vscode.workspace.onDidChangeWorkspaceFolders(invalidate));
    const provider={
        provideDebugConfigurations:()=>['launch','attach'].map(request=>({name:'iOS · Unreal '+(request==='attach'?'附加':'启动'),request,type})),
        async resolveDebugConfigurationWithSubstitutedVariables(f,cfg){
            try {
                f=f||folder();
                const opts=await config(f,cfg,true);
                if(!opts)return undefined;
                if(!fs.existsSync(opts.program)) throw Error('请先编译 iOS 主程序: '+opts.program);
                if(!opts.udid)opts.udid=await pick(f,false);
                if(!opts.udid)return undefined;
                if(!opts.bundleId)opts.bundleId=await pickApp(f,opts.udid);
                if(!opts.bundleId)return undefined;
                return opts;
            } catch(e){ notify(e);return undefined; }
        }
    };
    add(vscode.debug.registerDebugConfigurationProvider(type,provider));
    add(vscode.debug.registerDebugConfigurationProvider(type,
        {provideDebugConfigurations:provider.provideDebugConfigurations},vscode.DebugConfigurationProviderTriggerKind.Dynamic));
    add(vscode.debug.registerDebugAdapterDescriptorFactory(type,{
        createDebugAdapterDescriptor(session) {
            const t=tools((session.workspaceFolder||folder()).uri.fsPath);
            return new vscode.DebugAdapterExecutable(t.host,['-I','-B','-u',script('dap'),t.base,t.xcrossRoot,t.python]);
        }
    }));
}
module.exports={activate};
