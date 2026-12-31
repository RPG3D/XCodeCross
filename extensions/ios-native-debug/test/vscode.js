const assert = require('node:assert/strict');
const vscode = require('vscode');
const path = require('node:path');

exports.run = async function() {
    const ext = vscode.extensions.getExtension('rpg3d.ios-native-debug');
    assert.ok(ext);
    await ext.activate();
    const ids=await vscode.commands.getCommands(true);
    for(const action of ext.packageJSON.contributes.commands)assert.ok(ids.includes(action.command),action.command);
    const root = vscode.workspace.workspaceFolders[0].uri.fsPath;
    // Supply a known executable line from the test project's own build.
    const file=process.env.IOS_TEST_SOURCE;
    const line=Number(process.env.IOS_TEST_LINE)-1;
    assert.ok(file && Number.isInteger(line) && line>=0,'Set IOS_TEST_SOURCE and IOS_TEST_LINE');
    const document=await vscode.workspace.openTextDocument(path.resolve(root,file));
    const editor=await vscode.window.showTextDocument(document);
    editor.selection=new vscode.Selection(line,0,line,0);
    const result=await vscode.commands.executeCommand('iosNative.cursor');
    assert.ok(result?.locations>0,JSON.stringify(result));
    assert.equal(result.first.line,line+1);
    assert.ok(result.first.function);
    assert.equal(path.basename(result.first.file),path.basename(file));
    console.log('PASS iosNative.cursor',JSON.stringify(result));

    // Check VS Code starts the adapter. Deliberately reject a missing dSYM
    // before USB selection or connection, including on machines with a phone.
    let resolveFailure;
    const failure=new Promise(resolve=>{resolveFailure=resolve;});
    const tracker=vscode.debug.registerDebugAdapterTrackerFactory('ios-native',{
        createDebugAdapterTracker:()=>({
            onDidSendMessage:m=>{
                if (m.type==='response' && m.command==='attach') resolveFailure(m);
            }
        })
    });
    let timer;
    try {
        const outcome=vscode.debug.startDebugging(vscode.workspace.workspaceFolders[0],{
            type:'ios-native',request:'attach',name:'Probe configuration',udid:'TEST-NO-DEVICE',
            bundleId:'org.example.test',dsym:path.join(root,'nonexistent-test.dSYM')
        },{suppressDebugView:true,suppressDebugStatusbar:true}).catch(()=>false);
        const response=await Promise.race([failure,new Promise((_,reject)=>{
            timer=setTimeout(()=>reject(Error('No attach response')),15000);
        })]);
        assert.equal(response.success,false);
        assert.match(response.message,/nonexistent-test/);
        console.log('PASS VS Code DAP attach preflight');
        void outcome;
    } finally {
        clearTimeout(timer);
        tracker.dispose();
    }
};
