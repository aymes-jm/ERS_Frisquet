function setText(id,v){var e=document.getElementById(id);if(e){e.textContent=(v===null||v===undefined)?'--':String(v);}}
function setInput(id,value,dirtyKey){var e=document.getElementById(id);if(!e||dirty[dirtyKey]){return;}if(document.activeElement===e){return;}var s=String(value);if(e.value!==s){e.value=s;}}
function setSelect(id,value,dirtyKey){var e=document.getElementById(id);if(!e||dirty[dirtyKey]){return;}if(document.activeElement===e){return;}var s=String(value);if(e.value!==s){e.value=s;}}
var dirty={name:false,wifi:false};
var isAdmin=false;
var fullLoaded=false;
var netChain=Promise.resolve();
function queueNet(run){var p=netChain.then(run,run);netChain=p.then(function(){},function(){});return p;}
function fetchWithTimeout(url,opts,timeoutMs){
  opts=opts||{};
  var timer=null;var ctrl=null;
  if(typeof AbortController!=='undefined'){
    ctrl=new AbortController();opts.signal=ctrl.signal;
    timer=setTimeout(function(){try{ctrl.abort();}catch(e){}},timeoutMs||6000);
  }
  function done(){if(timer){clearTimeout(timer);timer=null;}}
  return fetch(url,opts).then(function(r){
    return r.text().then(function(t){
      var j=null;try{j=t?JSON.parse(t):null;}catch(e){}
      return {resp:r,body:j,text:t};
    });
  }).then(function(v){done();return v;},function(e){done();throw e;});
}
function updateAuthUI(){
  var els=document.querySelectorAll('.admin-only');
  for(var i=0;i<els.length;i++){els[i].hidden=!isAdmin;}
  var lv=document.getElementById('login_view');if(lv){lv.hidden=isAdmin;}
  var av=document.getElementById('admin_view');if(av){av.hidden=!isAdmin;}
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
  var admin=!!d.is_admin;
  if(admin!==isAdmin){isAdmin=admin;fullLoaded=false;updateAuthUI();}
  if(isAdmin){
    if(d.mdns_url!==undefined&&d.mdns_url!==null){setText('mdns_url',d.mdns_url);}
    if(d.name!==undefined&&d.name!==null){setInput('device_name',d.name,'name');}
    if(d.config_msg!==undefined){setText('config_msg',d.config_msg||'');}
    if(d.wifi_mode){setSelect('wifi_mode',d.wifi_mode,'wifi');}
    if(d.wifi_ssid){setInput('wifi_ssid',d.wifi_ssid,'wifi');}
    if(d.wifi_ap_ssid){setInput('wifi_ap_ssid',d.wifi_ap_ssid,'wifi');}
  }else{
    setText('config_msg','');
  }
}
function refreshData(){
  var full=isAdmin;
  var url=full?'/data?full=1':'/data';
  queueNet(function(){
    return fetchWithTimeout(url,{cache:'no-store',credentials:'same-origin'},5000);
  }).then(function(res){
    if(!res.resp.ok||!res.body){throw new Error('HTTP '+res.resp.status);}
    if(full){fullLoaded=true;}
    applyData(res.body);
    if(!full&&isAdmin&&!fullLoaded){
      queueNet(function(){
        return fetchWithTimeout('/data?full=1',{cache:'no-store',credentials:'same-origin'},5000);
      }).then(function(r2){
        if(r2.resp.ok&&r2.body){fullLoaded=true;applyData(r2.body);}
      }).catch(function(){});
    }
  }).catch(function(){}).then(function(){
    setTimeout(refreshData,2000);
  });
}
(function(){
  var fn=document.getElementById('form-name');
  if(fn){
    fn.addEventListener('input',function(){dirty.name=true;});
    fn.addEventListener('change',function(){dirty.name=true;});
    fn.addEventListener('submit',function(e){
      e.preventDefault();
      var inp=document.getElementById('device_name');
      var msg=document.getElementById('config_msg');
      if(!inp||!inp.value){if(msg){msg.textContent='Erreur : nom vide';}return;}
      queueNet(function(){
        return fetchWithTimeout('/config',{
          method:'POST',
          headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'fetch'},
          body:'name='+encodeURIComponent(inp.value),
          cache:'no-store',credentials:'same-origin'
        },6000);
      }).then(function(out){
        var j=out.body||{};
        if(!out.resp.ok||!j.ok){throw new Error(j.error||('HTTP '+out.resp.status));}
        dirty.name=false;
        if(msg){msg.textContent=j.message||'Nom réseau enregistré';}
        if(j.mdns_url){setText('mdns_url',j.mdns_url);}
      }).catch(function(err){
        if(msg){msg.textContent='Erreur : '+(err&&err.message?err.message:'connexion');}
      });
    });
  }
  var fw=document.getElementById('form-wifi');
  if(fw){
    fw.addEventListener('input',function(){dirty.wifi=true;});
    fw.addEventListener('change',function(){dirty.wifi=true;});
    fw.addEventListener('submit',function(e){
      e.preventDefault();
      var wm=document.getElementById('wifi_mode');
      var ss=document.getElementById('wifi_ssid');
      var pw=document.getElementById('wifi_password');
      var apss=document.getElementById('wifi_ap_ssid');
      var appw=document.getElementById('wifi_ap_password');
      var msg=document.getElementById('wifi_msg');
      if(!ss||!ss.value||!apss||!apss.value){if(msg){msg.textContent='Erreur : SSID STA et AP requis';}return;}
      if(msg){msg.textContent='';}
      var body='mode='+encodeURIComponent(wm?wm.value:'sta')+'&ssid='+encodeURIComponent(ss.value)+'&password='+encodeURIComponent(pw?pw.value:'')+'&ap_ssid='+encodeURIComponent(apss.value)+'&ap_password='+encodeURIComponent(appw?appw.value:'');
      queueNet(function(){
        return fetchWithTimeout('/wifi',{
          method:'POST',
          headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'fetch'},
          body:body,cache:'no-store',credentials:'same-origin'
        },8000);
      }).then(function(out){
        var j=out.body||{};
        if(!out.resp.ok||!j.ok){throw new Error(j.error||('HTTP '+out.resp.status));}
        dirty.wifi=false;
        if(pw){pw.value='';}
        if(appw){appw.value='';}
        if(msg){msg.textContent='WiFi enregistré — redémarrage du module en cours...';}
      }).catch(function(err){
        if(msg){msg.textContent='Erreur : '+(err&&err.message?err.message:'connexion');}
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
        return fetchWithTimeout('/login',{
          method:'POST',
          headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'fetch'},
          body:'password='+encodeURIComponent(inp.value),
          cache:'no-store',credentials:'same-origin'
        },6000);
      }).then(function(out){
        var j=out.body||{};
        if(!out.resp.ok||!j.ok){throw new Error(j.error||'Mot de passe incorrect');}
        if(msg){msg.textContent='';}
        inp.value='';
        isAdmin=true;fullLoaded=false;updateAuthUI();
        queueNet(function(){
          return fetchWithTimeout('/data?full=1',{cache:'no-store',credentials:'same-origin'},6000);
        }).then(function(r2){
          if(r2.resp.ok&&r2.body&&r2.body.is_admin){fullLoaded=true;applyData(r2.body);}
        }).catch(function(){});
      }).catch(function(err){
        if(msg){msg.textContent=(err&&err.message)?err.message:'Erreur de connexion';}
        inp.value='';
      });
    });
  }
  var flo=document.getElementById('form-logout');
  if(flo){
    flo.addEventListener('submit',function(e){
      e.preventDefault();
      isAdmin=false;fullLoaded=false;updateAuthUI();
      queueNet(function(){
        return fetchWithTimeout('/logout',{
          method:'POST',
          headers:{'X-Requested-With':'fetch'},
          cache:'no-store',credentials:'same-origin'
        },6000);
      }).then(function(out){
        if(!out.resp.ok){throw new Error('HTTP '+out.resp.status);}
        return queueNet(function(){
          return fetchWithTimeout('/data',{cache:'no-store',credentials:'same-origin'},5000);
        }).then(function(r2){
          if(r2.resp.ok&&r2.body){applyData(r2.body);}
        });
      }).catch(function(){});
    });
  }
  var fp=document.getElementById('form-password');
  if(fp){
    fp.addEventListener('input',function(){
      var msg=document.getElementById('password_msg');
      if(msg){msg.textContent='';}
    });
    fp.addEventListener('submit',function(e){
      e.preventDefault();
      var inp=document.getElementById('new_password');
      var msg=document.getElementById('password_msg');
      if(!inp||!inp.value){if(msg){msg.textContent='Erreur : mot de passe vide';}return;}
      queueNet(function(){
        return fetchWithTimeout('/password',{
          method:'POST',
          headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'fetch'},
          body:'new_password='+encodeURIComponent(inp.value),
          cache:'no-store',credentials:'same-origin'
        },6000);
      }).then(function(out){
        var j=out.body||{};
        if(!out.resp.ok||!j.ok){throw new Error(j.error||('HTTP '+out.resp.status));}
        inp.value='';
        if(msg){msg.textContent='Mot de passe modifié';}
      }).catch(function(err){
        if(msg){msg.textContent='Erreur : '+(err&&err.message?err.message:'connexion');}
      });
    });
  }
})();
updateAuthUI();
refreshData();
