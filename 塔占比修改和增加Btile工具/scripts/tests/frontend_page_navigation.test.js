const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../../frontend/assets/app.js'),'utf8');
test('page navigation hides each edge control and is limited to the generation page',()=>{
 const nodes=new Map(),byId=id=>{if(!nodes.has(id))nodes.set(id,{});return nodes.get(id);};
 const section={hidden:false};const context={byId,document:{documentElement:{scrollHeight:3000},querySelector:()=>section},window:{scrollY:0,innerHeight:800}};
 const start=source.indexOf('function updatePageNavigation(');assert.ok(start>=0);
 const end=source.slice(start+1).search(/\n(?:async )?function /);vm.runInNewContext(source.slice(start,start+end+1),context);
 context.updatePageNavigation();assert.equal(byId('back-to-top').hidden,true);assert.equal(byId('go-to-bottom').hidden,false);
 context.window.scrollY=1000;context.updatePageNavigation();assert.equal(byId('back-to-top').hidden,false);assert.equal(byId('go-to-bottom').hidden,false);
 context.window.scrollY=2200;context.updatePageNavigation();assert.equal(byId('go-to-bottom').hidden,true);
 section.hidden=true;context.updatePageNavigation();assert.equal(byId('page-navigation').hidden,true);
});
