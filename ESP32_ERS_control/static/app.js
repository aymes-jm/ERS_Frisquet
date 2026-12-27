function setText(id,v){var e=document.getElementById(id);if(e){e.textContent=(v===null||v===undefined)?'--':String(v);}}
var dirty={auto:false,manual:false,cfg:false};
function trackForm(id,key){var f=document.getElementById(id);if(!f){return;}f.addEventListener('input',function(){dirty[key]=true;});f.addEventListener('change',function(){dirty[key]=true;});}
trackForm('form-auto','auto');
trackForm('form-manual','manual');
trackForm('form-config','cfg');
function setInput(id,value,dirtyKey){var e=document.getElementById(id);if(!e||dirty[dirtyKey]){return;}if(document.activeElement===e){return;}var s=String(value);if(e.value!==s){e.value=s;}}
function setSelect(id,value,dirtyKey){var e=document.getElementById(id);if(!e||dirty[dirtyKey]){return;}if(document.activeElement===e){return;}var s=String(value);if(e.value!==s){e.value=s;}}
function refreshData(){
  var ctrl=null;var timer=null;var opts={cache:'no-store'};
  if(typeof AbortController!=='undefined'){ctrl=new AbortController();opts.signal=ctrl.signal;timer=setTimeout(function(){ctrl.abort();},4000);}
  fetch('/data',opts).then(function(r){return r.json();}).then(function(d){
    setText('utc',d.utc);setText('valid_count',d.valid_count);setText('last_read_utc',d.last_read_utc);
    setText('int_temp',d.int_temp);setText('int_hum',d.int_hum);setText('int_press',d.int_press);
    setText('ext_temp',d.ext_temp);setText('ext_unit',d.ext_unit);setText('ext_hum',d.ext_hum);
    setText('wind_act',d.wind_act);setText('wind_unit',d.wind_unit);setText('wind_avg',d.wind_avg);
    setText('wind_max',d.wind_max);setText('wind_dir',d.wind_dir);setText('ext_last_utc',d.ext_last_utc);
    setText('err',d.err);setText('cmd_status',d.status);setText('elapsed',d.elapsed);
    setText('control_mode',d.control_mode==='auto'?'AUTO (MPC)':'MANUEL');
    setText('mpc_model',d.mpc_model);
    setText('indoor_state',d.indoor_ok?'OK':'absent');
    setText('outdoor_state',d.outdoor_ok?'OK':'absent (repli Tint seul)');
    setText('mpc_status',d.mpc_status);
    setText('active_cmd',d.active_cmd===null?'--':d.active_cmd);
    setText('active_tw',d.active_tw===null?'--':Number(d.active_tw).toFixed(1));
    setText('next_cmd',d.next_cmd);
    setText('auto_msg',d.auto_msg||'--');
    setText('config_msg',d.config_msg||'--');
    if(!dirty.auto){setInput('auto_setpoint',Number(d.auto_setpoint).toFixed(1),'auto');setInput('max_cmd',d.max_cmd,'auto');}
    setSelect('mode',d.last_sent_mode,'manual');
    setInput('consigne',d.last_sent_setpoint,'manual');
    if(d.mpc_params){
      var ck=['n_pred','n_ctrl','delay_samples','tau_heating_h','tau_outdoor_h','gain_heating','gain_outdoor','pred_weight_base','pred_weight_gain','cmd_weight_base','cmd_weight_gain','level_weight'];
      for(var i=0;i<ck.length;i++){if(d.mpc_params[ck[i]]!==undefined){setInput('cfg_'+ck[i],d.mpc_params[ck[i]],'cfg');}}
    }
  }).catch(function(){}).then(function(){if(timer){clearTimeout(timer);}setTimeout(refreshData,2000);});
}
refreshData();

var chartWindow=21600;
var chartData=null;
function xPos(age,left,pw,W){var a=age;if(a<-W){a=-W;}if(a>0){a=0;}return left+(a+W)/W*pw;}
function drawChart(){
  var cv=document.getElementById('chart');if(!cv){return;}
  var ctx=cv.getContext('2d');var CW=cv.width;var CH=cv.height;
  ctx.clearRect(0,0,CW,CH);ctx.fillStyle='#ffffff';ctx.fillRect(0,0,CW,CH);
  var left=55;var right=55;var top=32;var bottom=34;var pw=CW-left-right;var ph=CH-top-bottom;
  ctx.font='12px sans-serif';
  if(!chartData||!chartData.samples||chartData.samples.length===0){
    ctx.fillStyle='#666';ctx.textAlign='center';ctx.textBaseline='middle';
    ctx.fillText('Pas encore de données (échantillonnage toutes les 30 s)',CW/2,CH/2);return;
  }
  var samples=chartData.samples;var W=chartWindow;
  var tmin=null,tmax=null;
  for(var i=0;i<samples.length;i++){
    var vals=[samples[i][1],samples[i][2],samples[i][4]];
    for(var j=0;j<3;j++){var v=vals[j];if(v!==null&&v!==undefined){if(tmin===null||v<tmin){tmin=v;}if(tmax===null||v>tmax){tmax=v;}}}
  }
  if(tmin===null){tmin=-10;tmax=30;}else{tmin=Math.floor(tmin-1);tmax=Math.ceil(tmax+1);if(tmax-tmin<2){tmax=tmin+2;}}
  function yTemp(v){return top+(tmax-v)/(tmax-tmin)*ph;}
  function yCmd(v){return top+(100-v)/100*ph;}
  ctx.strokeStyle='#e0e0e0';ctx.lineWidth=1;
  for(var g=0;g<=4;g++){
    var y=top+g*ph/4;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(left+pw,y);ctx.stroke();
    var tv=tmax-g*(tmax-tmin)/4;
    ctx.fillStyle='#333';ctx.textAlign='right';ctx.textBaseline='middle';ctx.fillText(tv.toFixed(1),left-6,y);
    ctx.textAlign='left';ctx.fillText(String(100-g*25),left+pw+6,y);
  }
  var wh=Math.round(W/3600);
  var xl=[left,left+pw/3,left+2*pw/3,left+pw];
  var xlab=['-'+wh+' h','-'+Math.round(wh*2/3)+' h','-'+Math.round(wh/3)+' h','maintenant'];
  ctx.fillStyle='#333';ctx.textAlign='center';ctx.textBaseline='top';
  for(var k=0;k<4;k++){ctx.fillText(xlab[k],xl[k],top+ph+8);}
  ctx.strokeStyle='#999';ctx.beginPath();ctx.moveTo(left,top);ctx.lineTo(left,top+ph);ctx.lineTo(left+pw,top+ph);ctx.lineTo(left+pw,top);ctx.stroke();
  function drawTemp(idx,color){
    ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();var started=false;
    for(var i=0;i<samples.length;i++){
      var v=samples[i][idx];if(v===null||v===undefined){started=false;continue;}
      var x=xPos(samples[i][0],left,pw,W);var y=yTemp(v);
      if(!started){ctx.moveTo(x,y);started=true;}else{ctx.lineTo(x,y);}
    }
    ctx.stroke();
  }
  function drawCommand(idx,color){
    ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();var started=false;var prevY=0;
    for(var i=0;i<samples.length;i++){
      var v=samples[i][idx];if(v===null||v===undefined){started=false;continue;}
      var x=xPos(samples[i][0],left,pw,W);var y=yCmd(v);
      if(!started){ctx.moveTo(x,y);started=true;}else{ctx.lineTo(x,prevY);ctx.lineTo(x,y);}
      prevY=y;
    }
    ctx.stroke();
  }
  drawTemp(1,'#1f77b4');
  drawTemp(2,'#2ca02c');
  drawTemp(4,'#ff7f0e');
  drawCommand(3,'#d62728');
  ctx.textAlign='left';ctx.textBaseline='middle';var lx=left;var ly=14;
  ctx.fillStyle='#1f77b4';ctx.fillRect(lx,ly-1,14,3);ctx.fillStyle='#333';ctx.fillText('Intérieur',lx+18,ly);lx+=125;
  ctx.fillStyle='#2ca02c';ctx.fillRect(lx,ly-1,14,3);ctx.fillStyle='#333';ctx.fillText('Extérieur',lx+18,ly);lx+=125;
  ctx.fillStyle='#ff7f0e';ctx.fillRect(lx,ly-1,14,3);ctx.fillStyle='#333';ctx.fillText('Tchauffage',lx+18,ly);lx+=135;
  ctx.fillStyle='#d62728';ctx.fillRect(lx,ly-1,14,3);ctx.fillStyle='#333';ctx.fillText('Commande % (0-100)',lx+18,ly);
}
function refreshHistory(){
  function nextPart(part,acc){
    var ctrl=null;var timer=null;var opts={cache:'no-store'};
    if(typeof AbortController!=='undefined'){ctrl=new AbortController();opts.signal=ctrl.signal;timer=setTimeout(function(){ctrl.abort();},4000);}
    fetch('/history?p='+part,opts).then(function(r){return r.json();}).then(function(d){
      if(timer){clearTimeout(timer);}
      chartWindow=d.window||21600;
      var ss=d.samples||[];for(var i=0;i<ss.length;i++){acc.samples.push(ss[i]);}
      var parts=d.parts||1;
      if(part+1<parts){setTimeout(function(){nextPart(part+1,acc);},80);}
      else{chartData=acc;drawChart();setTimeout(refreshHistory,30000);}
    }).catch(function(){if(timer){clearTimeout(timer);}setTimeout(refreshHistory,5000);});
  }
  nextPart(0,{samples:[]});
}
refreshHistory();
