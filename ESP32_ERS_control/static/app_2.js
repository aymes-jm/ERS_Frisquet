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
