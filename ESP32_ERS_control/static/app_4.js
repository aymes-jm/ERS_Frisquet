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
  drawLegend(ctx,lx,ly,'#ff7f0e','Tchauffage théorique (°C)');
}
function drawChart(){drawTempChart();drawCmdChart();}
function refreshHistory(){
  function nextPart(part,acc){
    queueNet(function(){
      return fetchWithTimeout('/history?p='+part,{cache:'no-store'},6000,'json');
    }).then(function(res){
      if(!res.resp.ok){throw new Error('HTTP '+res.resp.status);}
      var d=res.body;
      chartWindow=d.window||10800;
      var ss=d.samples||[];for(var i=0;i<ss.length;i++){acc.samples.push(ss[i]);}
      var parts=d.parts||1;
      if(part+1<parts){setTimeout(function(){nextPart(part+1,acc);},80);}
      else{chartData=acc;drawChart();setTimeout(refreshHistory,30000);}
    }).catch(function(){setTimeout(refreshHistory,5000);});
  }
  nextPart(0,{samples:[]});
}
refreshHistory();
