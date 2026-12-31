const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const unreal=require('../unreal');
function fixture(t) {
    const root=fs.mkdtempSync(path.join(os.tmpdir(),'ios Unreal '));
    t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
    const project=path.join(root,'Games','Client','Samples','First Game');
    fs.mkdirSync(path.join(project,'Config','IOS'),{recursive:true});
    fs.writeFileSync(path.join(project,'My_Game.uproject'),'{}');
    fs.writeFileSync(path.join(project,'Config','DefaultEngine.ini'),'BundleIdentifier=com.test.default\n');
    fs.writeFileSync(path.join(project,'Config','IOS','IOSEngine.ini'),'BundleIdentifier="com.demo.[PROJECT_NAME]"\n');
    return {root,project,file:path.join(project,'My_Game.uproject')};
}
test('Unreal adapter uses iOS override and can run from workspace or project',t=>{
    const {root,project,file}=fixture(t);
    for (const dir of [root,project]) {
        const target=unreal.resolve(dir,{},[file]);
        assert.equal(target.program,path.join(project,'Binaries','IOS','My_Game'));
        assert.equal(target.bundleId,'com.demo.MyGame');
        assert.equal(target.dsym,undefined);
    }
});
test('Release name, sidecar and explicit overrides',t=>{
    const {root,project,file}=fixture(t);
    const program=path.join(project,'Binaries','IOS','My_Game-IOS-DebugGame');
    fs.mkdirSync(program+'.dSYM',{recursive:true});
    const target=unreal.resolve(root,{project:file,configuration:'DebugGame',bundleId:'com.test.override',sourceMap:{'/app':'./Sources'}});
    assert.equal(target.dsym,program+'.dSYM');
    assert.equal(target.bundleId,'com.test.override');
    assert.equal(target.sourceMap['/app'],path.join(root,'Sources'));
});
test('Do not guess among projects',t=>{
    const {root,file}=fixture(t);
    fs.writeFileSync(path.join(root,'Other.uproject'),'{}');
    assert.throws(()=>unreal.resolve(root,{},[file,path.join(root,'Other.uproject')]),/多个/);
    assert.equal(unreal.resolve(root,{project:'Other.uproject'}).program,path.join(root,'Binaries','IOS','Other'));
});
test('Use Game launch receipt with custom target name, filter simulator and mismatched project',t=>{
    const {root,project,file}=fixture(t);
    const ios=path.join(project,'Binaries','IOS');
    fs.mkdirSync(ios,{recursive:true});
    function receipt(name,props) {
        fs.writeFileSync(path.join(ios,name),'');
        fs.writeFileSync(path.join(ios,name+'.target'),JSON.stringify({
            Launch:'$(ProjectDir)/Binaries/IOS/'+name, Project:'../../My_Game.uproject',
            Architecture:'arm64',Platform:'IOS',TargetType:'Game',Configuration:'Development',...props
        }));
    }
    receipt('ClientGame',{});
    receipt('Sim',{Architecture:'iossimulator'});
    receipt('Other',{Project:'../../Second.uproject'});
    receipt('Helper',{TargetType:'Program'});
    receipt('Release',{Configuration:'Shipping'});
    assert.equal(unreal.resolve(root,{project:file}).program,path.join(ios,'ClientGame'));
    receipt('SecondGame',{});
    assert.throws(()=>unreal.resolve(root,{project:file}),/多个/);
    assert.equal(unreal.resolve(root,{project:file,program:'external'}).program,path.join(root,'external'));
});
test('Read iOS-specific config, not an unrelated platform identifier',t=>{
    const {root,project,file}=fixture(t);
    const dir=path.join(project,'Platforms','IOS','Config');
    fs.mkdirSync(dir,{recursive:true});
    fs.writeFileSync(path.join(dir,'IOSEngine.ini'),
        '[/Script/AndroidRuntimeSettings.AndroidRuntimeSettings]\nBundleIdentifier=wrong\n'+
        '[/Script/MacTargetPlatform.XcodeProjectSettings]\nBundleIdentifier=com.example.ios\n');
    assert.equal(unreal.resolve(root,{},[file]).bundleId,'com.example.ios');
});
test('Allow prebuilt program without a uproject and detect a Payload build',t=>{
    const {root,project,file}=fixture(t);
    const app=path.join(project,'Binaries','IOS','Payload','My_Game.app');
    fs.mkdirSync(app,{recursive:true});
    fs.writeFileSync(path.join(app,'My_Game'),'');
    assert.equal(unreal.resolve(root,{},[file]).program,path.join(app,'My_Game'));
    const target=unreal.resolve(root,{program:'${workspaceFolder}/Game',bundleId:'org.example.test'});
    assert.equal(target.program,path.join(root,'Game'));
    assert.equal(target.project,undefined);
});
test('All debugger actions resolve to contributed commands',()=>{
    const {contributes}=require('../package.json');
    const commands=new Set(contributes.commands.map(c=>c.command));
    for(const item of Object.values(contributes.menus).flat())assert.ok(commands.has(item.command));
    for(const cfg of contributes.debuggers[0].initialConfigurations) assert.equal(cfg.type,'ios-native');
});
