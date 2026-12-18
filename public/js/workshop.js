'use strict'
// A local draft uses dkc_… only in the import panel. Server identities are per seat.
const workshop=(()=>{
  let renderer
  const images=new Map(),jobs=new Map()
  const msg=(fr,en,it)=>({fr,en,it}[currentLanguage]||en)
  const label=()=>msg('Cartes personnalisées','Custom cards','Carte personalizzate')
  const ask=()=>msg('Le créateur doit activer « Cartes personnalisées » dans le menu en haut à droite.','Ask the host to enable Custom cards in the top-right menu.','Il creatore deve attivare Carte personalizzate nel menu in alto a destra.')
  const manual=()=>msg('Les créations nécessitent une partie manuelle hors tournoi.','Custom cards require a manual game outside tournaments.','Le carte personalizzate richiedono una partita manuale fuori torneo.')
  function controls(){
    const mode=latestState?.workshop,b=$('#workshopToggle')
    b.classList.toggle('hidden',!mode?.canToggle&&!mode?.enabled)
    b.textContent=label()
    b.disabled=!mode?.canToggle||!!mode.locked
    b.setAttribute('aria-pressed',String(!!mode?.enabled))
    b.title=mode?.locked?msg('Activé pour cette partie','Enabled for this game','Attive per questa partita'):label()
    const hint=$('#workshopGuide')
    hint.hidden=!mode?.available||mode.enabled||!mode.canToggle
    hint.textContent=msg('Activer les créations dans le menu de la table','Enable custom cards in the table menu','Attiva le carte personalizzate nel menu del tavolo')
    $('#workshopFileButton').textContent=msg('Ouvrir un deck DK','Open a DK deck','Apri un mazzo DK')
    $('#workshopState').textContent=!mode?.available?'':mode.enabled?label()+' · '+msg('Activées','Enabled','Attive'):msg('Cartes officielles','Official cards','Carte ufficiali')
    $('#workshopState').classList.toggle('enabled',!!mode?.enabled)
  }
  function loadRenderer(){
    if(!renderer)renderer=new Promise((ok,no)=>{
      const s=document.createElement('script')
      s.src=staticAsset('workshop/renderer.js')
      s.onload=()=>window.workshopRenderer?ok(window.workshopRenderer):s.onerror()
      s.onerror=()=>{renderer=null;no(Error(t('importReadFailed')))}
      document.head.append(s)
    })
    return renderer
  }
  function imageFor(card){
    const c=card.printData,lang=c.texts[currentLanguage]?.name?currentLanguage:c.lang
    const key=card.id+'-'+lang
    if(images.has(key))return images.get(key)
    const temp='card-back.webp#'+key
    if(jobs.get(key)!==card){
      jobs.set(key,card)
      loadRenderer().then(async kit=>{
        if(cardsById.get(card.id)!==card)return
        const {view}=await kit.compose({...c,lang})
        const blob=await new Promise(ok=>view.toBlob(ok,'image/webp',.94))
        if(cardsById.get(card.id)!==card)return
        if(!blob)throw Error(t('importReadFailed'))
        const url=URL.createObjectURL(blob)
        images.set(key,url)
        for(const img of document.images)if(img.getAttribute('src')===temp)img.src=url
      }).catch(e=>{console.warn(e);showToast(t('importReadFailed'),true)}).finally(()=>{if(jobs.get(key)===card)jobs.delete(key)})
    }
    return temp
  }
  function register(cards){
    const temps={G:'phlegmatic',B:'vitreous',P:'melancholic',Y:'capricious',R:'choleric',H:'hollow',T:'transcendent'}
    for(const [id,c] of Object.entries(cards)){
      const translations={},m=c.type==='manifestation'
      for(const [lang,v] of Object.entries(c.texts)){
        if(v.name)translations[lang]={name:v.name,effect:v.effect,subType:v.sub}
      }
      const previous=cardsById.get(id)
      if(previous&&id.startsWith('dkc_')){
        if(JSON.stringify(previous.printData)===JSON.stringify(c))continue
        for(const [key,url] of images)if(key.startsWith(id+'-')){URL.revokeObjectURL(url);images.delete(key)}
      }
      const types={fr:['Manifestation','Volonté éphémère','Volonté persistante'],en:['Manifestation','Ephemeral Will','Persistent Will'],it:['Manifestazione','Volontà Effimera','Volontà Persistente']}
      const colors={fr:['Flegmatique','Vitreux','Mélancolique','Capricieux','Colérique','Creux','Transcendant'],en:['Phlegmatic','Vitreous','Melancholic','Capricious','Choleric','Hollow','Transcendent'],it:['Flemmatico','Vitreo','Melanconico','Capriccioso','Collerico','Vacuo','Trascendente']}
      for(const lang of Object.keys(types)){
        translations[lang]??={}
        translations[lang].typeLabel=types[lang][m?0:c.type==='ephemeral_will'?1:2]
        translations[lang].color=c.colors.map(k=>colors[lang]['GBPYRHT'.indexOf(k)]).join(' / ')
      }
      const card={id,printData:c,translations,...translations[c.lang],type:c.type,artist:c.artist,
        typeLabel:m?'Manifestation':c.type==='ephemeral_will'?'Ephemeral Will':'Persistent Will',
        points:c.points,temperaments:c.colors.map(k=>temps[k]),color:c.colors.map(k=>temps[k]).join(' / '),
        power:m?c.symbols.length:null,cost:m?null:c.symbols.length,powerCost:[...c.symbols].map(k=>'{'+k+'}').join(''),
        collectionNumber:c.number,collectorCode:(c.setCode||'AT')+'-'+String(c.number).padStart(3,'0')}
      cardsById.set(id,card)
    }
  }
  function stage(deck){
    const ids=new Set(deck.groups.flatMap(g=>g.cardIds).filter(k=>typeof k==='string'&&k.startsWith('dkc_')))
    if(!ids.size&&!deck.customCards)return
    if(!latestState?.workshop?.enabled)throw Error(latestState?.workshop?.available?ask():manual())
    const invalid=()=>{throw Error(msg('Deck incomplet. Utilisez l’export KKO de DK.','Incomplete deck. Use the KKO export in DK.','Mazzo incompleto. Usa l’esportazione KKO di DK.'))}
    if(!deck.customCards||ids.size>36||Object.keys(deck.customCards).length!==ids.size||new Blob([JSON.stringify(deck)]).size>900000)invalid()
    for(const id of ids){
      const c=deck.customCards[id]
      if(!/^dkc_[\w-]{1,90}$/.test(id)||!c||!['fr','it','en'].includes(c.lang)||!c.texts?.[c.lang]?.name||
        !Object.values(c.texts).every(v=>v&&['name','sub','effect'].every(k=>typeof v[k]==='string'))||
        !['manifestation','ephemeral_will','persistent_will'].includes(c.type)||!Array.isArray(c.colors)||
        !c.colors.length||c.colors.length>2||!c.colors.every(k=>/^[GBPYRHT]$/.test(k))||
        typeof c.symbols!=='string'||!/^[GBPYRHT]{0,16}$/.test(c.symbols)||!Number.isInteger(c.points)||
        (c.image&&!/^data:image\/webp;base64,[a-z0-9+\/]+=*$/i.test(c.image))||!/^[a-z0-9_-]*$/i.test(c.art||''))invalid()
    }
    register(deck.customCards)
  }
  async function inspect(card,box){
    const kit=await loadRenderer()
    await kit.fontsReady
    if(inspectCurrentId!==card.id)return
    const text=kit.effectTokens(cardField(card,'effect'),card.type==='manifestation')
    const fragment=document.createDocumentFragment()
    for(const run of CardMarkdown.parts(text)){
      let parent=fragment
      for(const tag of run.tags)parent=parent.appendChild(document.createElement(tag))
      for(const token of run.text.split(/(\{[PC]:[GBPYRHT]\})/g)){
        if(!/^\{[PC]:[GBPYRHT]\}$/.test(token)){parent.append(token);continue}
        const img=new Image()
        img.alt=token;img.src=kit.symbol(token[1],token[3]);img.className='wk-symbol'
        parent.append(img)
      }
    }
    box.replaceChildren(fragment)
  }
  function init(){
    $('#workshopGuide').onclick=()=>{
      $('#gameMoreMenu').open=true
      $('#gameScreen').classList.add('header-peek')
      $('#workshopToggle').focus({preventScroll:true})
    }
    $('#workshopToggle').onclick=()=>send({type:'set_workshop',enabled:!latestState.workshop.enabled})
    $('#workshopFileButton').onclick=()=>$('#workshopFile').click()
    $('#workshopFile').onchange=async e=>{
      const file=e.target.files[0];e.target.value=''
      if(!file)return
      const area=$('#importDeckText')
      area.value='';area.dispatchEvent(new Event('input'))
      try{
        if(file.size>1000000)throw Error(msg('Fichier trop lourd.','File too large.','File troppo grande.'))
        const deck=JSON.parse(await file.text())
        if(!Array.isArray(deck.groups)||!deck.groups.some(g=>g.cardIds?.length))throw Error(t('importReadFailed'))
        stageDeckImport(deck,deck.name||file.name,true)
      }catch(err){
        $('#importSelectionStatus').textContent=err instanceof SyntaxError?t('importReadFailed'):err.message
        $('#importSelectionStatus').classList.add('invalid')
      }
    }
    controls()
  }
  function clear(){
    for(const [key,value] of cardsById)if(value.printData)cardsById.delete(key)
    for(const url of images.values())URL.revokeObjectURL(url)
    images.clear();jobs.clear()
  }
  return {register,clear,controls,init,imageFor,stage,inspect}
})()
