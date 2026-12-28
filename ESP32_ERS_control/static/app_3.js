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
  var fw=document.getElementById('form-wifi');
  if(fw){
    fw.addEventListener('submit',function(e){
      e.preventDefault();
      if(applyState.wifi==='en cours'){return;}
      var ss=document.getElementById('wifi_ssid');
      var pw=document.getElementById('wifi_password');
      var msg=document.getElementById('wifi_msg');
      if(!ss||!ss.value){if(msg){msg.textContent='Erreur : SSID requis';}return;}
      setApplyState('wifi','en cours');
      if(msg){msg.textContent='';}
      queueNet(function(){
        return fetchWithTimeout('/wifi',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'fetch'},body:'ssid='+encodeURIComponent(ss.value)+'&password='+encodeURIComponent(pw?pw.value:''),cache:'no-store',credentials:'same-origin'},8000,'json');
      }).then(function(out){
        var r=out.resp;var j=out.body||{};
        if(!r.ok||!j.ok){throw new Error(j.error||('HTTP '+r.status));}
        dirty.wifi=false;
        if(pw){pw.value='';}
        if(msg){msg.textContent='WiFi enregistré — redémarrage du module en cours...';}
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
