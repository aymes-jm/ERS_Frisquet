function setText(id,v){var e=document.getElementById(id);if(e){e.textContent=(v===null||v===undefined)?'--':String(v);}}
var dirtyName=false;
var form=document.getElementById('form-name');
if(form){
  form.addEventListener('input',function(){dirtyName=true;});
  form.addEventListener('change',function(){dirtyName=true;});
}
function applyData(d){
  setText('utc',d.utc);
  setText('valid_count',d.valid_count);
  setText('last_read_utc',d.last_read_utc);
  setText('temp',(d.temp===null||d.temp===undefined)?'--':Number(d.temp).toFixed(2)+' °C');
  setText('hum',(d.hum===null||d.hum===undefined)?'--':Number(d.hum).toFixed(2)+' %');
  setText('press',(d.press===null||d.press===undefined)?'--':Number(d.press).toFixed(2)+' hPa');
  setText('err',d.err);
  var errEl=document.getElementById('err');
  if(errEl){errEl.className=(d.err==='Aucune')?'ok':'err';}
  setText('mdns_url',d.mdns_url||('http://'+(d.name||'sensor')+'.local/'));
  var inp=document.getElementById('device_name');
  if(inp&&!dirtyName&&document.activeElement!==inp&&d.name!==undefined){inp.value=String(d.name);}
  setText('config_msg',d.config_msg||'');
}
function refreshData(){
  fetch('/data',{cache:'no-store'}).then(function(r){return r.json();}).then(applyData).catch(function(){}).then(function(){setTimeout(refreshData,2000);});
}
refreshData();
