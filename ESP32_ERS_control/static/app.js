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
function applyData(d){
  var admin=!!d.is_admin;
  if(isAdmin!==admin){isAdmin=admin;updateAuthUI();}
  setText('utc',d.utc);setText('valid_count',d.valid_count);setText('last_read_utc',d.last_read_utc);
  setText('int_temp',d.int_temp);setText('int_hum',d.int_hum);setText('int_press',d.int_press);
  setText('ext_temp',d.ext_temp);setText('ext_unit',d.ext_unit);setText('ext_hum',d.ext_hum);
  setText('wind_act',d.wind_act);setText('wind_unit',d.wind_unit);setText('wind_avg',d.wind_avg);
  setText('wind_max',d.wind_max);setText('wind_dir',d.wind_dir);setText('ext_last_utc',d.ext_last_utc);
  setText('err',d.err);
  var errEl=document.getElementById('err');
  if(errEl){errEl.className=(d.err==='Aucune')?'ok':'err';}
  setText('cmd_status',d.status);setText('elapsed',d.elapsed);
  var cmLabel=MODE_LABELS[d.control_mode]||String(d.control_mode||'--');
  setText('control_mode',cmLabel);
  setText('summary_mode',cmLabel);
  setText('mode_active',cmLabel);
  setText('mpc_model',d.mpc_model);
  setText('indoor_state',d.indoor_ok?'OK':'absent');
  setText('outdoor_state',d.outdoor_ok?'OK':'absent (repli Tint seul)');
  setText('mpc_status',d.mpc_status);
  setText('active_cmd',d.active_cmd===null?'--':d.active_cmd);
  setText('active_tw',d.active_tw===null?'--':Number(d.active_tw).toFixed(1));
  var tintText='--';
  if(d.int_temp!==null&&d.int_temp!==undefined&&d.int_temp!=='--'){
    var tintVal=Number(d.int_temp);
    if(!isNaN(tintVal)){tintText=tintVal.toFixed(1)+' °C';}
  }
  setText('summary_tint',tintText);
  var spText='--';
  if((d.control_mode==='auto'||d.control_mode==='day_night')&&d.effective_setpoint!==null&&d.effective_setpoint!==undefined){
    spText=Number(d.effective_setpoint).toFixed(1)+' °C';
  }else if(d.control_mode==='manual'){
    spText='manuel';
  }else if(d.control_mode==='stop'){
    spText='arrêt';
  }
  setText('summary_setpoint',spText);
  setText('dn_phase',d.dn_phase||'--');
  setText('dn_current',(d.dn_current_setpoint!==null&&d.dn_current_setpoint!==undefined)?Number(d.dn_current_setpoint).toFixed(1):'--');
  setText('dn_day_lbl',(d.dn_day_setpoint!==null&&d.dn_day_setpoint!==undefined)?Number(d.dn_day_setpoint).toFixed(1):'--');
  setText('dn_night_lbl',(d.dn_night_setpoint!==null&&d.dn_night_setpoint!==undefined)?Number(d.dn_night_setpoint).toFixed(1):'--');
  setText('dn_day_start_lbl',d.dn_day_start||'--');
  setText('dn_night_start_lbl',d.dn_night_start||'--');
  var cmdText='--';
  if(d.active_cmd!==null&&d.active_cmd!==undefined){
    cmdText=String(d.active_cmd)+' %';
    var twTheory=(d.active_tw_theory!==undefined)?d.active_tw_theory:d.active_tw;
    if(twTheory!==null&&twTheory!==undefined){
      cmdText+=' ('+Number(twTheory).toFixed(1)+' °C)';
    }
  }
  setText('summary_cmd',cmdText);
  var circText='non actif';
  if(d.circulator_on===true){circText='ON (chauffage autorisé)';}
  else if(d.circulator_on===false){circText='OFF (commande 0 %)';}
  setText('circulator_state',circText);
  if(d.text_trend_c_per_h!==undefined&&d.text_trend_c_per_h!==null){
    var tt=Number(d.text_trend_c_per_h);
    setText('text_trend',(tt>=0?'+':'')+tt.toFixed(2)+' °C/h');
  }else{
    setText('text_trend','--');
  }
  var est=d.estim||{};var eh=est.heat||{};var et=est.text||{};
  if(eh.ready){
    setText('est_tau_h',Number(eh.tau).toFixed(2)+' ± '+Number(eh.tau_sigma).toFixed(2)+' h');
    setText('est_kh',Number(eh.gain).toFixed(6)+' ± '+Number(eh.gain_sigma).toFixed(6));
  }else{
    setText('est_tau_h','--');setText('est_kh','--');
  }
  if(et.ready){
    setText('est_tau_o',Number(et.tau).toFixed(2)+' ± '+Number(et.tau_sigma).toFixed(2)+' h');
    setText('est_ko',Number(et.gain).toFixed(6)+' ± '+Number(et.gain_sigma).toFixed(6));
  }else{
    setText('est_tau_o','--');setText('est_ko','--');
  }
  var hn=eh.n||0;var tn=et.n||0;
  setText('est_samples','Échantillons — chauffage (>10 %) : '+hn+(eh.ready?'':' (en cours)')+' | extérieur (|ΔText| ≥ 0,5 °C/h) : '+tn+(et.ready?'':' (en cours)')+' | minimum 12.');
  setText('next_cmd',d.next_cmd);
  setText('auto_msg',d.auto_msg||'');
  setText('config_msg',d.config_msg||'');
  if(!dirty.auto){setInput('auto_setpoint',Number(d.auto_setpoint).toFixed(1),'auto');setInput('max_cmd',d.max_cmd,'auto');}
  if(d.auto_mode!==undefined){setSelect('auto_mode',d.auto_mode,'auto');}
  if(!dirty.dn){
    setInput('dn_day_setpoint',Number(d.dn_day_setpoint).toFixed(1),'dn');
    setInput('dn_night_setpoint',Number(d.dn_night_setpoint).toFixed(1),'dn');
    setInput('dn_day_start',d.dn_day_start,'dn');
    setInput('dn_night_start',d.dn_night_start,'dn');
    setInput('dn_transition_h',d.dn_transition_h,'dn');
    setInput('dn_steps',d.dn_steps,'dn');
    setInput('dn_max_cmd',d.max_cmd,'dn');
  }
  if(d.auto_mode!==undefined){setSelect('dn_auto_mode',d.auto_mode,'dn');}
  setSelect('mode',d.last_sent_mode,'manual');
  setInput('consigne',d.last_sent_setpoint,'manual');
  if(d.mpc_params){
    paramsLoaded=true;
    var ck=['n_pred','n_ctrl','delay_samples','tau_outdoor_h','text_trend_window_h','hyst_delta_c','hyst_min_on_min','hyst_min_off_min','hyst_min_cmd_pct','pred_weight_base','pred_weight_gain','cmd_weight_base','cmd_weight_gain','level_weight','tau_heating_h_eco','gain_heating_eco','gain_outdoor_eco','tau_heating_h_confort','gain_heating_confort','gain_outdoor_confort','tau_heating_h_hors_gel','gain_heating_hors_gel','gain_outdoor_hors_gel'];
    for(var i=0;i<ck.length;i++){if(d.mpc_params[ck[i]]!==undefined){setInput('cfg_'+ck[i],d.mpc_params[ck[i]],'cfg');}}
    if(d.mpc_params.hyst_enabled!==undefined){setSelect('cfg_hyst_enabled',d.mpc_params.hyst_enabled,'cfg');}
  }
  if(!dirty.security){
    if(d.web_watchdog_enabled!==undefined){setSelect('sec_web_enabled',d.web_watchdog_enabled?'1':'0','security');}
    if(d.web_watchdog_hours!==undefined){setInput('sec_web_hours',Number(d.web_watchdog_hours).toFixed(1),'security');}
    if(d.temp_stop_enabled!==undefined){setSelect('sec_temp_enabled',d.temp_stop_enabled?'1':'0','security');}
    if(d.temp_stop_c!==undefined){setInput('sec_temp_c',Number(d.temp_stop_c).toFixed(1),'security');}
  }
  setText('security_msg',d.security_msg||'');
  setText('safety_status',d.safety_status||'Aucune');
  if(!dirty.wifi){
    if(d.wifi_mode!==undefined&&d.wifi_mode!==null){setSelect('wifi_mode',d.wifi_mode,'wifi');updateWifiModeUI();}
    if(d.wifi_ssid!==undefined&&d.wifi_ssid!==null){setInput('wifi_ssid',d.wifi_ssid,'wifi');}
    if(d.wifi_ap_ssid!==undefined&&d.wifi_ap_ssid!==null){setInput('wifi_ap_ssid',d.wifi_ap_ssid,'wifi');}
  }
  var bl=document.getElementById('boot_log');
  if(bl){
    var bootLabels={WDT:'Watchdog',PWRON:'Mise sous tension / brownout',HARD:'Reset matériel / logiciel / panique',SOFT:'Soft reset',DEEPSLEEP:'Réveil deepsleep',UNKNOWN:'Inconnue'};
    var items=d.boot_log||[];
    var bhtml='';
    for(var bi=items.length-1;bi>=0;bi--){
      var it=items[bi]||{};
      var c=it.cause||'UNKNOWN';
      var lab=bootLabels[c]||String(c);
      var when=it.time?String(it.time):'en attente NTP';
      lab=lab.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
      when=when.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
      bhtml+='<li>'+lab+' — '+when+'</li>';
    }
    if(!bhtml){bhtml='<li>Aucun démarrage enregistré</li>';}
    bl.innerHTML=bhtml;
  }
  if(!opModeTouched&&MODE_LABELS[d.control_mode]){selectOpMode(d.control_mode);}
}
function fetchWithTimeout(url,opts,timeoutMs,bodyKind){
  opts=opts||{};
  var ctrl=null;var timer=null;
  if(typeof AbortController!=='undefined'){
    ctrl=new AbortController();
    opts.signal=ctrl.signal;
    timer=setTimeout(function(){try{ctrl.abort();}catch(e){}},timeoutMs||6000);
  }
  function done(){if(timer){clearTimeout(timer);timer=null;}}
  return fetch(url,opts).then(function(r){
    if(bodyKind==='text'){
      return r.text().then(function(t){return {resp:r,body:t};});
    }
    if(bodyKind==='json'){
      return r.json().then(function(j){return {resp:r,body:j};});
    }
    return r;
  }).then(function(v){done();return v;},function(e){done();throw e;});
}
var dataEpoch=0;
var paramsLoaded=false;
// File d'attente réseau : une seule requête HTTP à la fois depuis la page
// (le tas lwIP de l'ESP32 ne supporte pas plusieurs transferts simultanés).
var netChain=Promise.resolve();
function queueNet(run){
  var p=netChain.then(run,run);
  netChain=p.then(function(){},function(){});
  return p;
}
function fetchDataSerial(timeoutMs,full){
  return queueNet(function(){
    return fetchWithTimeout(full?'/data?full=1':'/data',{cache:'no-store',credentials:'same-origin'},timeoutMs||5000,'json');
  });
}
function refreshData(){
  var epoch=dataEpoch;
  fetchDataSerial(5000,false).then(function(res){
    if(!res.resp.ok){throw new Error('HTTP '+res.resp.status);}
    var d=res.body;
    if(epoch===dataEpoch){applyData(d);}
    if(d&&d.is_admin&&!d.mpc_params&&!paramsLoaded){
      paramsLoaded=true;
      var ep2=dataEpoch;
      fetchDataSerial(6000,true).then(function(r2){
        if(r2.resp.ok&&r2.body&&ep2===dataEpoch){paramsLoaded=true;applyData(r2.body);}
      },function(){paramsLoaded=false;});
    }
  }).catch(function(){}).then(function(){
    setTimeout(refreshData,3000);
  });
}
function formQuery(f){
  var parts=[];var els=f.elements;
  for(var i=0;i<els.length;i++){
    var el=els[i];if(!el.name||el.disabled||el.type==='submit'){continue;}
    parts.push(encodeURIComponent(el.name)+'='+encodeURIComponent(el.value));
  }
  return parts.join('&');
}
function submitForm(kind,form){
  if(applyState[kind]==='en cours'){return;}
  var action=form.getAttribute('action')||'/';
  var q=formQuery(form);
  var url=action+(q?('?'+q):'');
  setApplyState(kind,'en cours');
  queueNet(function(){
    return fetchWithTimeout(url,{cache:'no-store',credentials:'same-origin',headers:{'X-Requested-With':'fetch'}},7000,'json');
  }).then(function(res){
    if(!res.resp.ok){throw new Error('HTTP '+res.resp.status);}
    var actionOk=!(res.body&&res.body.ok===false);
    if(actionOk){
      if(kind==='auto'){dirty.auto=false;}
      else if(kind==='dn'){dirty.dn=false;}
      else if(kind==='manual'){dirty.manual=false;}
      else if(kind==='config'){dirty.cfg=false;}
      else if(kind==='security'){dirty.security=false;}
      // Toute requête /data lancée avant la commande est périmée.
      dataEpoch++;
      // Confirmation immédiate : l'état "appliqué" reste visible même si
      // le rafraîchissement /data échoue juste après.
      setApplyState(kind,'appliqué');
    }else{
      setApplyState(kind,'standby');
    }
    return fetchDataSerial(6000,kind==='config').then(function(dres){
      if(!dres.resp.ok){return {actionOk:actionOk,d:null};}
      return {actionOk:actionOk,d:dres.body};
    },function(){
      return {actionOk:actionOk,d:null};
    });
  }).then(function(r){
    if(!r.d){return;}
    var d=r.d;
    var ok;
    if(kind==='auto'){
      ok=r.actionOk&&(d.control_mode==='auto'&&(!d.auto_msg||d.auto_msg.indexOf('Erreur')!==0));
    }else if(kind==='dn'){
      ok=r.actionOk&&(d.control_mode==='day_night'&&(!d.auto_msg||d.auto_msg.indexOf('Erreur')!==0));
    }else if(kind==='manual'){
      ok=r.actionOk&&(d.control_mode==='manual'&&(!d.status||d.status.indexOf('Erreur')!==0));
    }else if(kind==='stop'){
      ok=r.actionOk&&(d.control_mode==='stop');
    }else if(kind==='security'){
      ok=r.actionOk&&(d.security_msg==='Paramètres de sécurité appliqués');
    }else{
      ok=r.actionOk&&(d.config_msg==='Configuration MPC appliquée');
    }
    setApplyState(kind,ok?'appliqué':'standby');
    applyData(d);
  }).catch(function(){
    setApplyState(kind,'standby');
  });
}
(function(){
  for(var mi=0;mi<OP_MODES.length;mi++){
    (function(m){
      var r=document.getElementById('op_mode_'+m);
      if(r){r.addEventListener('change',function(){if(r.checked){opModeTouched=true;showModePanel(m);}});}
    })(OP_MODES[mi]);
  }
  var fa=document.getElementById('form-auto');
  if(fa){fa.addEventListener('submit',function(e){e.preventDefault();submitForm('auto',fa);});}
  var fdn=document.getElementById('form-day_night');
  if(fdn){fdn.addEventListener('submit',function(e){e.preventDefault();submitForm('dn',fdn);});}
  var fstop=document.getElementById('form-stop');
  if(fstop){fstop.addEventListener('submit',function(e){e.preventDefault();submitForm('stop',fstop);});}
  var fm=document.getElementById('form-manual');
  if(fm){fm.addEventListener('submit',function(e){e.preventDefault();submitForm('manual',fm);});}
  var fc=document.getElementById('form-config');
  if(fc){fc.addEventListener('submit',function(e){e.preventDefault();submitForm('config',fc);});}
  var fs=document.getElementById('form-security');
  if(fs){fs.addEventListener('submit',function(e){e.preventDefault();submitForm('security',fs);});}
  var tbm=document.getElementById('tab_btn_modes');
  if(tbm){tbm.addEventListener('click',function(){showAdminTab('modes');});}
  var tbs=document.getElementById('tab_btn_security');
  if(tbs){tbs.addEventListener('click',function(){showAdminTab('security');});}
  var tbw=document.getElementById('tab_btn_wifi');
  if(tbw){tbw.addEventListener('click',function(){showAdminTab('wifi');});}
  var wmSel=document.getElementById('wifi_mode');
  if(wmSel){wmSel.addEventListener('change',function(){updateWifiModeUI();});}
  updateWifiModeUI();
  var fw=document.getElementById('form-wifi');
  if(fw){
    fw.addEventListener('submit',function(e){
      e.preventDefault();
      if(applyState.wifi==='en cours'){return;}
      var wm=document.getElementById('wifi_mode');
      var ss=document.getElementById('wifi_ssid');
      var pw=document.getElementById('wifi_password');
      var apss=document.getElementById('wifi_ap_ssid');
      var appw=document.getElementById('wifi_ap_password');
      var msg=document.getElementById('wifi_msg');
      if(!ss||!ss.value||!apss||!apss.value){if(msg){msg.textContent='Erreur : SSID STA et AP requis';}return;}
      setApplyState('wifi','en cours');
      if(msg){msg.textContent='';}
      var body='mode='+encodeURIComponent(wm?wm.value:'sta')+'&ssid='+encodeURIComponent(ss.value)+'&password='+encodeURIComponent(pw?pw.value:'')+'&ap_ssid='+encodeURIComponent(apss.value)+'&ap_password='+encodeURIComponent(appw?appw.value:'');
      queueNet(function(){
        return fetchWithTimeout('/wifi',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'fetch'},body:body,cache:'no-store',credentials:'same-origin'},8000,'json');
      }).then(function(out){
        var r=out.resp;var j=out.body||{};
        if(!r.ok||!j.ok){throw new Error(j.error||('HTTP '+r.status));}
        dirty.wifi=false;
        if(pw){pw.value='';}
        if(appw){appw.value='';}
        if(msg){msg.textContent='Wifi enregistré — redémarrage du module en cours...';}
        setApplyState('wifi','appliqué');
        dataEpoch++;
      }).catch(function(err){
        if(msg){msg.textContent='Erreur : '+(err&&err.message?err.message:'connexion');}
        setApplyState('wifi','standby');
      });
    });
  }
  var fl=document.getElementById('form-login');
  if(fl){
    fl.addEventListener('submit',function(e){
      e.preventDefault();
      var inp=document.getElementById('login_password');
      var msg=document.getElementById('login_msg');
      if(!inp){return;}
      if(msg){msg.textContent='Connexion...';}
      queueNet(function(){
        return fetchWithTimeout('/login',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'password='+encodeURIComponent(inp.value),cache:'no-store',credentials:'same-origin'},6000,'json');
      }).then(function(out){
          var r=out.resp;var j=out.body||{};
          return {ok:(r.ok&&!!j.ok),error:j.error||''};
        })
        .then(function(res){
          if(res.ok){
            if(msg){msg.textContent='';}
            inp.value='';
            // Pas de rechargement complet : on récupère /data avec la nouvelle
            // session et on affiche immédiatement l'interface admin (évite un
            // second chargement de tous les assets sur l'ESP32).
            paramsLoaded=false;
            dataEpoch++;
            // Affiche l'interface admin immédiatement, puis recharge /data
            // complet (mpc_params) sans bloquer le retour visuel.
            isAdmin=true;updateAuthUI();
            fetchDataSerial(6000,true).then(function(dres){
              if(dres.resp.ok&&dres.body&&dres.body.is_admin){
                paramsLoaded=true;applyData(dres.body);
              }
              // En cas d'échec, le polling /data suivant (3 s) rétablira l'UI.
            },function(){});
          }
          else{if(msg){msg.textContent=res.error||'Mot de passe incorrect';}inp.value='';}
        }).catch(function(){if(msg){msg.textContent='Erreur de connexion';}});
    });
  }
  var flo=document.getElementById('form-logout');
  if(flo){
    flo.addEventListener('submit',function(e){
      e.preventDefault();
      // Déconnexion sans rechargement complet de la page (évite de
      // retélécharger tous les assets et de fragiliser la pile lwIP).
      dataEpoch++;
      paramsLoaded=false;
      adminTab='modes';
      isAdmin=false;updateAuthUI();
      queueNet(function(){
        return fetchWithTimeout('/logout',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'X-Requested-With':'fetch'}},6000,'json');
      }).then(function(out){
        if(!out.resp.ok){throw new Error('HTTP '+out.resp.status);}
        return fetchDataSerial(6000,false).then(function(dres){
          if(dres.resp.ok&&dres.body){applyData(dres.body);}
        },function(){});
      }).catch(function(){});
    });
  }
  var fp=document.getElementById('form-password');
  if(fp){
    fp.addEventListener('input',function(){if(applyState.password!=='en cours'){setApplyState('password','standby');}});
    fp.addEventListener('submit',function(e){
      e.preventDefault();
      if(applyState.password==='en cours'){return;}
      var inp=document.getElementById('new_password');
      var msg=document.getElementById('password_msg');
      if(!inp||!inp.value){if(msg){msg.textContent='Erreur : mot de passe vide';}return;}
      setApplyState('password','en cours');
      queueNet(function(){
        return fetchWithTimeout('/password',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'new_password='+encodeURIComponent(inp.value),cache:'no-store',credentials:'same-origin'},6000,'json');
      }).then(function(out){
        var r=out.resp;var j=out.body||{};
        return {ok:(r.ok&&!!j.ok),error:j.error||''};
      })
        .then(function(res){
          if(res.ok){inp.value='';if(msg){msg.textContent='Mot de passe modifié';}setApplyState('password','appliqué');}
          else{if(msg){msg.textContent=res.error||'Erreur';}setApplyState('password','standby');}
        }).catch(function(){if(msg){msg.textContent='Erreur de connexion';}setApplyState('password','standby');});
    });
  }
})();
refreshData();

var chartWindow=21600;
var chartData=null;
function xPos(age,left,pw,W){var a=age;if(a<-W){a=-W;}if(a>0){a=0;}return left+(a+W)/W*pw;}
function chartSetup(id){
  var cv=document.getElementById(id);if(!cv){return null;}
  var ctx=cv.getContext('2d');var CW=cv.width;var CH=cv.height;
  ctx.clearRect(0,0,CW,CH);ctx.fillStyle='#ffffff';ctx.fillRect(0,0,CW,CH);
  ctx.font='12px sans-serif';
  return {ctx:ctx,CW:CW,CH:CH};
}
function chartNoData(ctx,CW,CH){
  ctx.fillStyle='#666';ctx.textAlign='center';ctx.textBaseline='middle';
  ctx.fillText('Pas encore de données (échantillonnage toutes les 30 s)',CW/2,CH/2);
}
function drawAxes(ctx,left,top,pw,ph,W){
  ctx.strokeStyle='#e0e0e0';ctx.lineWidth=1;
  for(var g=0;g<=4;g++){
    var y=top+g*ph/4;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(left+pw,y);ctx.stroke();
  }
  var wh=Math.round(W/3600);
  var xl=[left,left+pw/3,left+2*pw/3,left+pw];
  var xlab=['-'+wh+' h','-'+Math.round(wh*2/3)+' h','-'+Math.round(wh/3)+' h','- 0h'];
  ctx.fillStyle='#333';ctx.textAlign='center';ctx.textBaseline='top';
  for(var k=0;k<4;k++){ctx.fillText(xlab[k],xl[k],top+ph+8);}
  ctx.strokeStyle='#999';ctx.lineWidth=1;ctx.beginPath();
  ctx.moveTo(left,top);ctx.lineTo(left,top+ph);ctx.lineTo(left+pw,top+ph);ctx.lineTo(left+pw,top);ctx.stroke();
}
function drawLegend(ctx,x,y,color,label){
  ctx.fillStyle=color;ctx.fillRect(x,y-1,14,3);
  ctx.fillStyle='#333';ctx.textAlign='left';ctx.textBaseline='middle';ctx.fillText(label,x+18,y);
  return x+30+ctx.measureText(label).width;
}
function drawLine(ctx,samples,idx,color,left,pw,W,yFn,step){
  ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();
  var started=false;var prevY=0;
  for(var i=0;i<samples.length;i++){
    var v=samples[i][idx];if(v===null||v===undefined){started=false;continue;}
    var x=xPos(samples[i][0],left,pw,W);var y=yFn(v);
    if(!started){ctx.moveTo(x,y);started=true;}
    else if(step){ctx.lineTo(x,prevY);ctx.lineTo(x,y);}
    else{ctx.lineTo(x,y);}
    prevY=y;
  }
  ctx.stroke();
}
function drawTempChart(){
  var c=chartSetup('chart-temp');if(!c){return;}
  var ctx=c.ctx,CW=c.CW,CH=c.CH;
  if(!chartData||!chartData.samples||chartData.samples.length===0){chartNoData(ctx,CW,CH);return;}
  var samples=chartData.samples;var W=chartWindow;
  var left=68,right=72,top=32,bottom=34;
  var pw=CW-left-right,ph=CH-top-bottom;
  var tmin=null,tmax=null;
  for(var i=0;i<samples.length;i++){
    var vals=[samples[i][1],samples[i][2]];
    for(var j=0;j<vals.length;j++){
      var v=vals[j];
      if(v!==null&&v!==undefined){if(tmin===null||v<tmin){tmin=v;}if(tmax===null||v>tmax){tmax=v;}}
    }
  }
  if(tmin===null){tmin=-10;tmax=30;}else{tmin=Math.floor(tmin-1);tmax=Math.ceil(tmax+1);if(tmax-tmin<2){tmax=tmin+2;}}
  function yTemp(v){return top+(tmax-v)/(tmax-tmin)*ph;}
  drawAxes(ctx,left,top,pw,ph,W);
  for(var g=0;g<=4;g++){
    var y=top+g*ph/4;
    var tv=tmax-g*(tmax-tmin)/4;
    ctx.fillStyle='#333';ctx.textAlign='right';ctx.textBaseline='middle';ctx.fillText(tv.toFixed(1)+' °C',left-6,y);
    ctx.textAlign='left';ctx.fillText(tv.toFixed(1)+' °C',left+pw+6,y);
  }
  drawLine(ctx,samples,1,'#1f77b4',left,pw,W,yTemp,false);
  drawLine(ctx,samples,2,'#2ca02c',left,pw,W,yTemp,false);
  var lx=left;var ly=14;
  lx=drawLegend(ctx,lx,ly,'#1f77b4','Tint (intérieur)')+12;
  drawLegend(ctx,lx,ly,'#2ca02c','Text (extérieur)');
}
function drawCmdChart(){
  var c=chartSetup('chart-cmd');if(!c){return;}
  var ctx=c.ctx,CW=c.CW,CH=c.CH;
  if(!chartData||!chartData.samples||chartData.samples.length===0){chartNoData(ctx,CW,CH);return;}
  var samples=chartData.samples;var W=chartWindow;
  var left=68,right=72,top=32,bottom=34;
  var pw=CW-left-right,ph=CH-top-bottom;
  var twmin=null,twmax=null;
  for(var i=0;i<samples.length;i++){
    var v=samples[i][4];
    if(v!==null&&v!==undefined){if(twmin===null||v<twmin){twmin=v;}if(twmax===null||v>twmax){twmax=v;}}
  }
  if(twmin===null){twmin=0;twmax=40;}else{twmin=Math.floor(twmin-1);twmax=Math.ceil(twmax+1);if(twmax-twmin<2){twmax=twmin+2;}}
  function yCmd(v){return top+(100-v)/100*ph;}
  function yTw(v){return top+(twmax-v)/(twmax-twmin)*ph;}
  drawAxes(ctx,left,top,pw,ph,W);
  for(var g=0;g<=4;g++){
    var y=top+g*ph/4;
    var cmdPct=100-g*25;
    var tw=twmax-g*(twmax-twmin)/4;
    ctx.fillStyle='#333';ctx.textAlign='right';ctx.textBaseline='middle';ctx.fillText(String(cmdPct)+' %',left-6,y);
    ctx.textAlign='left';ctx.fillText(tw.toFixed(1)+' °C',left+pw+6,y);
  }
  drawLine(ctx,samples,3,'#d62728',left,pw,W,yCmd,true);
  drawLine(ctx,samples,4,'#ff7f0e',left,pw,W,yTw,false);
  var lx=left;var ly=14;
  lx=drawLegend(ctx,lx,ly,'#d62728','Commande chaudière (%)')+12;
  drawLegend(ctx,lx,ly,'#ff7f0e','Tchauffage (°C)');
}
function drawChart(){drawTempChart();drawCmdChart();}
function refreshHistory(){
  function nextPart(part,acc){
    queueNet(function(){
      return fetchWithTimeout('/history?p='+part,{cache:'no-store'},6000,'json');
    }).then(function(res){
      if(!res.resp.ok){throw new Error('HTTP '+res.resp.status);}
      var d=res.body;
      chartWindow=d.window||21600;
      var ss=d.samples||[];for(var i=0;i<ss.length;i++){acc.samples.push(ss[i]);}
      var parts=d.parts||1;
      if(part+1<parts){setTimeout(function(){nextPart(part+1,acc);},80);}
      else{chartData=acc;drawChart();setTimeout(refreshHistory,30000);}
    }).catch(function(){setTimeout(refreshHistory,5000);});
  }
  nextPart(0,{samples:[]});
}
refreshHistory();
