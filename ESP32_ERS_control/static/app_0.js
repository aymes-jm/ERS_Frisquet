function setText(id,v){var e=document.getElementById(id);if(e){e.textContent=(v===null||v===undefined)?'--':String(v);}}
var dirty={auto:false,manual:false,cfg:false,dn:false,security:false,wifi:false};
var applyState={auto:'standby',manual:'standby',config:'standby',password:'standby',dn:'standby',stop:'standby',security:'standby',wifi:'standby'};
var applyTimers={auto:null,manual:null,config:null,password:null,dn:null,stop:null,security:null,wifi:null};
var isAdmin=null;
var adminTab='modes';
var opModeTouched=false;
var OP_MODES=['stop','manual','auto','day_night'];
var MODE_LABELS={stop:'ARRÊT',manual:'MANUEL',auto:'RÉGULATION (MPC)',day_night:'JOUR/NUIT (MPC)'};
function showModePanel(mode){
  for(var i=0;i<OP_MODES.length;i++){
    var m=OP_MODES[i];
    var p=document.getElementById('panel-'+m);
    if(p){p.hidden=(m!==mode);}
    var r=document.getElementById('op_mode_'+m);
    var o=document.getElementById('opt_'+m);
    if(o){o.className='mode-option'+((r&&r.checked)?' selected':'');}
  }
}
function selectOpMode(mode){
  for(var i=0;i<OP_MODES.length;i++){
    var r=document.getElementById('op_mode_'+OP_MODES[i]);
    if(r){r.checked=(OP_MODES[i]===mode);}
  }
  showModePanel(mode);
}
function showAdminTab(name){
  adminTab=name;
  var mc=document.getElementById('mode_card');
  var sc=document.getElementById('security_card');
  var wc=document.getElementById('wifi_card');
  if(mc){mc.hidden=!isAdmin||name!=='modes';}
  if(sc){sc.hidden=!isAdmin||name!=='security';}
  if(wc){wc.hidden=!isAdmin||name!=='wifi';}
  var tb1=document.getElementById('tab_btn_modes');
  var tb2=document.getElementById('tab_btn_security');
  var tb3=document.getElementById('tab_btn_wifi');
  if(tb1){tb1.className='tab-btn'+(name==='modes'?' active':'');tb1.setAttribute('aria-selected',name==='modes'?'true':'false');}
  if(tb2){tb2.className='tab-btn'+(name==='security'?' active':'');tb2.setAttribute('aria-selected',name==='security'?'true':'false');}
  if(tb3){tb3.className='tab-btn'+(name==='wifi'?' active':'');tb3.setAttribute('aria-selected',name==='wifi'?'true':'false');}
}
function updateAuthUI(){
  var admin=!!isAdmin;
  var els=document.querySelectorAll('.admin-only');
  for(var i=0;i<els.length;i++){els[i].hidden=!admin;}
  var lv=document.getElementById('login_view');if(lv){lv.hidden=admin;}
  var av=document.getElementById('admin_view');if(av){av.hidden=!admin;}
  showAdminTab(adminTab);
}
function setApplyState(kind,state){
  applyState[kind]=state;
  if(applyTimers[kind]){clearTimeout(applyTimers[kind]);applyTimers[kind]=null;}
  var e=document.getElementById(kind+'_state');if(e){
    e.textContent=state;
    var cls=state==='en cours'?'loading':(state==='appliqué'?'applied':'standby');
    e.className='apply-state state-'+cls;
  }
  if(state==='appliqué'){
    applyTimers[kind]=setTimeout(function(){
      applyTimers[kind]=null;
      if(applyState[kind]==='appliqué'){setApplyState(kind,'standby');}
    },5000);
  }
}
function trackForm(id,dirtyKey,stateKey){
  var f=document.getElementById(id);if(!f){return;}
  function changed(){
    dirty[dirtyKey]=true;
    if(stateKey&&applyState[stateKey]!=='en cours'){
      applyState[stateKey]='standby';setApplyState(stateKey,'standby');
    }
  }
  f.addEventListener('input',changed);
  f.addEventListener('change',changed);
}
trackForm('form-auto','auto','auto');
trackForm('form-day_night','dn','dn');
trackForm('form-manual','manual','manual');
trackForm('form-config','cfg','config');
trackForm('form-security','security','security');
trackForm('form-wifi','wifi','wifi');
function updateWifiModeUI(){
  var m=document.getElementById('wifi_mode');
  var sf=document.getElementById('wifi_sta_fields');
  var af=document.getElementById('wifi_ap_fields');
  if(!m){return;}
  var isAp=(m.value==='ap');
  if(sf){sf.hidden=isAp;}
  if(af){af.hidden=!isAp;}
}
function setInput(id,value,dirtyKey){var e=document.getElementById(id);if(!e||dirty[dirtyKey]){return;}if(document.activeElement===e){return;}var s=String(value);if(e.value!==s){e.value=s;}}
function setSelect(id,value,dirtyKey){var e=document.getElementById(id);if(!e||dirty[dirtyKey]){return;}if(document.activeElement===e){return;}var s=String(value);if(e.value!==s){e.value=s;}}
