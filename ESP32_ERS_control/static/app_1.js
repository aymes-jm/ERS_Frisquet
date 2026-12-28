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
