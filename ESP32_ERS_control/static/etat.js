function setText(id,v){var e=document.getElementById(id);if(e){e.textContent=(v===null||v===undefined)?'--':String(v);}}
function fmtBytes(v){
  if(v===null||v===undefined||isNaN(Number(v))){return '--';}
  var n=Number(v);
  return String(n)+' o ('+(n/1024).toFixed(1)+' Ko)';
}
function applyEtat(d){
  setText('utc',d.utc);
  var errEl=document.getElementById('err');
  if(errEl){
    setText('err',d.err||'Aucune');
    errEl.className=(d.err==='Aucune'||!d.err)?'ok':'err';
  }
  var mem=d.mem||{};
  setText('mem_gc_free',fmtBytes(mem.gc_free));
  setText('mem_gc_alloc',fmtBytes(mem.gc_alloc));
  setText('mem_idf_free',fmtBytes(mem.idf_free));
  setText('mem_idf_total',fmtBytes(mem.idf_total));
  var pct='--';
  if(mem.idf_total){
    pct=(100.0*Number(mem.idf_free)/Number(mem.idf_total)).toFixed(1)+' %';
  }
  setText('mem_idf_pct',pct);
  setText('mem_idf_largest',fmtBytes(mem.idf_largest));
  setText('mem_idf_min',fmtBytes(mem.idf_min));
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
}
function refreshEtat(){
  var opts={cache:'no-store'};
  var ctrl=null;var timer=null;
  if(typeof AbortController!=='undefined'){
    ctrl=new AbortController();opts.signal=ctrl.signal;
    timer=setTimeout(function(){try{ctrl.abort();}catch(e){}},5000);
  }
  function done(){if(timer){clearTimeout(timer);timer=null;}}
  fetch('/data',opts).then(function(r){
    if(!r.ok){throw new Error('HTTP '+r.status);}
    return r.json();
  }).then(applyEtat).catch(function(){}).then(function(){
    done();
    setTimeout(refreshEtat,3000);
  });
}
refreshEtat();
