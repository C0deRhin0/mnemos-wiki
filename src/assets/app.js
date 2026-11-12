(() => {
  const canvas = document.getElementById('knowledge-graph');
  const noteClose = document.getElementById('note-close');
  if (noteClose) {
    const params = new URLSearchParams(window.location.search);
    const returnParam = params.get('return');
    let target = noteClose.dataset.returnDefault || '/';
    try {
      if (returnParam) {
        const resolved = new URL(returnParam, window.location.href);
        if (resolved.origin === window.location.origin) target = resolved.href;
      } else if (document.referrer) {
        const referrer = new URL(document.referrer);
        if (referrer.origin === window.location.origin) target = referrer.href;
      }
    } catch (_error) { /* noop */ }
    noteClose.addEventListener('click', () => { window.location.href = target; });
  }
  const publishedBody=document.querySelector('.markdown-note');
  if (publishedBody) {
    const headings=[...publishedBody.querySelectorAll('h1,h2,h3,h4,h5,h6')];
    const pageTitle=document.querySelector('.wiki-reader-header h1[id]');
    const used=new Set(pageTitle?[pageTitle.id]:[]);
    const toc=document.createElement('nav');
    toc.setAttribute('aria-label','On this page');
    const disclosure=document.createElement('details');
    disclosure.className='wiki-reader-contents';
    const summary=document.createElement('summary');
    summary.textContent='On this page';
    disclosure.append(summary,toc);
    const wide=window.matchMedia('(min-width: 1080px)');
    disclosure.open=wide.matches;
    wide.addEventListener('change',event=>{disclosure.open=event.matches});
    for(const heading of headings){
      const base='heading-'+(heading.textContent.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'')||'section');
      let id=base;
      for(let count=2;used.has(id);count++)id=base+'-'+count;
      used.add(id);if(!heading.id)heading.id=id;
      const link=document.createElement('a');link.href='#'+heading.id;link.textContent=heading.textContent;toc.append(link);
    }
    if(headings.length>=2)publishedBody.before(disclosure);
    if(/^#heading-[a-z0-9-]+$/.test(location.hash))document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }
  if (!canvas) return;

  canvas.closest('.graph-shell').hidden = false;
  const libraryLink = document.querySelector('.wiki-editor-entry');
  if (libraryLink) libraryLink.textContent = 'Library';

  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const glCanvas = document.getElementById('knowledge-graph-3d');
  const ctx = canvas.getContext('2d', { alpha: true });
  const gl = glCanvas ? glCanvas.getContext('webgl', { alpha: true, antialias: true }) : null;
  const detail = document.getElementById('graph-detail');
  const filters = document.getElementById('graph-filters');
  const filterToggle = document.getElementById('filter-toggle');
  const filterPopover = document.getElementById('graph-filter-popover');
  const layoutControls = document.getElementById('graph-layouts');
  const renderingControls = document.getElementById('graph-rendering');
  const movementControls = document.getElementById('graph-movement');
  const titleControls = document.getElementById('graph-titles');
  const status = document.getElementById('graph-status');
  const brand = document.getElementById('graph-brand');

  const MIN_ZOOM = .035;
  const MAX_CAMERA_DISTANCE = 12000;
  const MIN_PERSPECTIVE_DEPTH = 360;
  const NOTE_TITLE_ZOOM = .22;
  const REGION_TITLE_END = .42;
  const DEFAULTS = {
    mode: 'macro', visibleType: 'all', zoom: 1, panX: 0, panY: 0,
    cameraYaw: 0.62, cameraPitch: -0.36, cameraDistance: 900,
    rendering: '2d', movementTarget: 1, motion: 1, titleMode: 'on', motionPhase: 0
  };

  const colors = {
    memory: [0.65, 0.55, 0.98, 1], document: [0.18, 0.83, 0.75, 1], session: [0.49, 0.83, 0.98, 1],
    project: [0.98, 0.45, 0.31, 1], decision: [0.97, 0.72, 0.33, 1], entity: [0.27, 0.83, 0.51, 1],
    note: [0.82, 0.84, 0.88, 1], cluster: [0.95, 0.94, 0.92, 1], index: [0.77, 0.69, 0.91, 1]
  };
  const spaceColors=[
    [.77,.69,.91,1],[.42,.75,.90,1],[.53,.82,.66,1],
    [.93,.71,.48,1],[.86,.60,.74,1],[.66,.77,.91,1]
  ];
  const toCss = ([r,g,b,a]) => `rgba(${Math.round(r*255)},${Math.round(g*255)},${Math.round(b*255)},${a})`;

  const state = {
    allNodes: [], allLinks: [], nodes: [], links: [], mode: 'macro', visibleType: 'all', visibleSpace: 'all',
    zoom: 1, panX: 0, panY: 0, selected: null, hover: null,
    cameraYaw: 0.62, cameraPitch: -0.36, cameraDistance: 900,
    started: false, frameCount: 0, rendering: '2d', movementTarget: 1, motion: 1,
    titleMode: 'on', showAllLinks: false, motionPhase: 0,
    stars: [], glProgram: null, glAttrs: null, glBuffers: null,
    activePointers: new Map(), gesture: null, pointer: null
  };
  window.__mnemosGraph = state;

  const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
  const setStatus = (text) => { if (status) status.textContent = text; };
  const graphStatus = (prefix) => {
    updateGraphNavigation();
    if (prefix) return prefix;
    return state.mode==='macro'
      ? 'Space overview · '+visibleNodes().filter(node=>node.type==='cluster').length+' spaces'
      : visibleNodes().filter(node=>!['space','index'].includes(node.type)&&node.id!=='index').length+' visible notes and files';
  };
  const rect = () => canvas.getBoundingClientRect();
  const canvasPoint = (event) => {
    const r = rect();
    return { x: event.clientX - r.left, y: event.clientY - r.top };
  };
  const screenToWorld = (point) => {
    const r = rect();
    return { x: (point.x - r.width / 2 - state.panX) / state.zoom, y: (point.y - r.height / 2 - state.panY) / state.zoom };
  };
  const worldToScreen = (x, y) => {
    const r = rect();
    return { x: r.width / 2 + state.panX + x * state.zoom, y: r.height / 2 + state.panY + y * state.zoom };
  };
  const byId = () => new Map(state.nodes.map((node) => [node.id, node]));
  let spaceParents=new Map();
  function withinSpace(id,scope){
    if(scope==='all')return true;
    while(id){if(id===scope)return true;id=spaceParents.get(id)}
    return false;
  }
  const visibleNodes = () => state.nodes.filter((node) => {const space=state.visibleSpace==='all'||node.id==='index'||withinSpace(node.workspace,state.visibleSpace);const type=state.visibleType==='all'||node.id==='index'||node.type===state.visibleType||(node.type==='cluster'&&node.memberTypes.has(state.visibleType));return space&&type;});
  const currentGraphUrl = () => {
    const url = new URL(window.location.href);
    const params = url.searchParams;
    params.set('view','graph');
    params.set('layout', state.mode);
    params.set('rendering', state.rendering);
    params.set('movement', state.movementTarget ? 'on' : 'off');
    params.set('titles', state.titleMode);
    params.set('filter', state.visibleType);
    if (state.showAllLinks) params.set('links','all'); else params.delete('links');
    params.set('space', state.visibleSpace);
    params.set('zoom', state.zoom.toFixed(4));
    params.set('panX', Math.round(state.panX).toString());
    params.set('panY', Math.round(state.panY).toString());
    params.set('cameraYaw', state.cameraYaw.toFixed(4));
    params.set('cameraPitch', state.cameraPitch.toFixed(4));
    params.set('cameraDistance', state.cameraDistance.toFixed(2));
    return url;
  };
  const syncHistoryState = (replace = true) => {
    const url = currentGraphUrl();
    const method = replace ? 'replaceState' : 'pushState';
    try { window.history?.[method]?.({ graphView: true, href: url.href }, '', url); } catch (_error) { /* noop */ }
  };
  const graphReturnHref = (rawUrl) => {
    if (!rawUrl || rawUrl === '#') return '#';
    const base = currentGraphUrl();
    const target = new URL(rawUrl, window.location.href);
    target.searchParams.set('return', `${base.pathname}${base.search}${base.hash}`);
    return target.href;
  };

  function applyInitialUrlState() {
    const params = new URL(window.location.href).searchParams;
    const mode = params.get('layout');
    const rendering = params.get('rendering');
    const movement = params.get('movement');
    const titles = params.get('titles');
    const filter = params.get('filter');
    const numberParam = (name) => {
      const value = params.get(name);
      if (value === null || value === '') return null;
      const parsed = Number(value);
      return Number.isFinite(parsed) ? parsed : null;
    };
    state.mode = mode === 'micro' ? 'micro' : DEFAULTS.mode;
    state.rendering = rendering === '3d' ? '3d' : DEFAULTS.rendering;
    state.movementTarget = movement === 'off' || reduceMotion.matches ? 0 : 1;
    state.motion = state.movementTarget;
    state.titleMode = titles === 'off' ? 'off' : DEFAULTS.titleMode;
    state.showAllLinks=params.get('links')==='all';
    state.visibleType = filter || DEFAULTS.visibleType;
    state.visibleSpace = params.get('space') || 'all';
    state.zoom = clamp(numberParam('zoom') ?? DEFAULTS.zoom, MIN_ZOOM, 5.5);
    state.panX = numberParam('panX') ?? DEFAULTS.panX;
    state.panY = numberParam('panY') ?? DEFAULTS.panY;
    state.cameraYaw = numberParam('cameraYaw') ?? DEFAULTS.cameraYaw;
    state.cameraPitch = clamp(numberParam('cameraPitch') ?? DEFAULTS.cameraPitch, -1.18, 1.18);
    state.cameraDistance = clamp(numberParam('cameraDistance') ?? DEFAULTS.cameraDistance, minCameraDistance(), MAX_CAMERA_DISTANCE);
  }

  function syncControlState() {
    const allLinks=document.getElementById('graph-all-links');
    allLinks?.setAttribute('aria-pressed',String(state.showAllLinks));
    allLinks?.classList.toggle('active',state.showAllLinks);
    if (layoutControls) layoutControls.querySelectorAll('[data-layout]').forEach((button) => button.classList.toggle('active', (button.dataset.layout || 'macro') === state.mode));
    if (renderingControls) renderingControls.querySelectorAll('[data-rendering]').forEach((button) => button.classList.toggle('active', (button.dataset.rendering || '2d') === state.rendering));
    if (movementControls) movementControls.querySelectorAll('[data-movement]').forEach((button) => button.classList.toggle('active', (button.dataset.movement || 'on') === (state.movementTarget ? 'on' : 'off')));
    if (titleControls) titleControls.querySelectorAll('[data-titles]').forEach((button) => button.classList.toggle('active', (button.dataset.titles || 'on') === state.titleMode));
    if (filters) { filters.querySelectorAll('[data-type]').forEach((button) => button.classList.toggle('active', (button.dataset.type || 'all') === state.visibleType)); filters.querySelectorAll('[data-space]').forEach((button)=>button.classList.toggle('active',(button.dataset.space||'all')===state.visibleSpace)); }
  }
  const degreesFor = (links) => {
    const degrees = new Map();
    links.forEach((link) => {
      degrees.set(link.source, (degrees.get(link.source) || 0) + 1);
      degrees.set(link.target, (degrees.get(link.target) || 0) + 1);
    });
    return degrees;
  };

  function resize() {
    const r = rect();
    const ratio = window.devicePixelRatio || 1;
    [canvas, glCanvas].filter(Boolean).forEach((target) => {
      target.width = Math.max(320, Math.floor(r.width * ratio));
      target.height = Math.max(360, Math.floor(r.height * ratio));
    });
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    if (gl) gl.viewport(0, 0, glCanvas.width, glCanvas.height);
    buildStars();
  }

  function buildStars() {
    const r = rect();
    const count = Math.max(70, Math.floor((r.width * r.height) / 26000));
    state.stars = Array.from({ length: count }, (_, i) => ({
      x: Math.abs((Math.sin(i * 12.9898) * 43758.5453) % 1) * r.width,
      y: Math.abs((Math.sin(i * 78.233) * 23421.631) % 1) * r.height,
      r: .35 + (i % 3) * .18,
      a: Math.abs((Math.sin(i * 2.41) * .38) + .32)
    }));
  }

  function transformNode(node, extras = {}) {
    return { ...node, vx: 0, vy: 0, vz: 0, x: 0, y: 0, z: 0, r: 7, sx: 0, sy: 0, scale: 1, displayX: 0, displayY: 0, displayZ: 0, ...extras };
  }

  function buildModeGraph(mode) {
    const all = state.allNodes;
    const allLinks = state.allLinks;
    const degrees = degreesFor(allLinks);
    if (mode === 'micro') {
      const visible=state.visibleSpace==='all'?all:all.filter(node=>withinSpace(node.workspace,state.visibleSpace));
      const ids=new Set(visible.map(node=>node.id));
      return {
        nodes:visible.map(node=>transformNode(node,{degree:degrees.get(node.id)||0})),
        links:allLinks.filter(edge=>ids.has(edge.source)&&ids.has(edge.target)),
      };
    }

    const parent = state.visibleSpace==='all'?null:state.visibleSpace;
    const center = all.find(n=>n.id===(parent?'space/'+parent:'index'));
    const children = all.filter(n=>n.type==='space'&&(n.parent||null)===parent);
    const groups=children.map(space=>{
      const members=all.filter(n=>n.type!=='space'&&withinSpace(n.workspace,space.workspace));
      return transformNode({...space,type:'cluster',summary:members.length+' notes in '+space.path,
        bundle:members.slice(0,12)}, {degree:members.length,clusterSize:members.length,memberTypes:new Set(members.map(item=>item.type))});
    });
    const direct=parent?all.filter(n=>n.type!=='space'&&n.workspace===parent):[];
    const visible=[...groups,...direct];
    return {nodes:center?[transformNode(center,{degree:visible.length}),...visible]:visible,
      links:center?visible.map(n=>({source:center.id,target:n.id,kind:'space'})):[]};

  }

  const goldenAngle=Math.PI*(3-Math.sqrt(5));

  function packClouds(clouds, gap) {
    const placed=[];
    for (const cloud of clouds) {
      let step=0,x=0,y=0;
      while (placed.some(other=>Math.hypot(x-other.x,y-other.y)<cloud.radius+other.radius+gap)) {
        step++;
        const distance=32*Math.sqrt(step);
        const angle=step*goldenAngle;
        x=Math.cos(angle)*distance;
        y=Math.sin(angle)*distance;
      }
      placed.push({...cloud,x,y});
    }
    return placed;
  }

  function layoutMicro() {
    const scope=state.visibleSpace==='all'?null:state.visibleSpace;
    const entries=new Map();
    for (const node of state.nodes) {
      const space=node.workspace||null;
      if (!entries.has(space)) entries.set(space,[]);
      entries.get(space).push(node);
    }
    const children=new Map();
    for (const space of entries.keys()) {
      if (!space || space===scope) continue;
      const parent=spaceParents.get(space)||null;
      const container=entries.has(parent)?parent:scope;
      if (!children.has(container)) children.set(container,[]);
      children.get(container).push(space);
    }

    function buildCloud(space,depth,color) {
      const direct=(entries.get(space)||[]).sort((a,b)=>
        Number(b.type==='space'||b.id==='index')-Number(a.type==='space'||a.id==='index')||a.id.localeCompare(b.id));
      const own=direct.map((node,index)=>{
        const angle=index*goldenAngle+Math.sin(index*1.73)*.045;
        const radius=31*Math.sqrt(index)+Math.sin(index*2.17)*5;
        node.group=space;
        node.spaceColor=color;
        return {node,x:Math.cos(angle)*radius,y:Math.sin(angle)*radius};
      });
      const branches=(children.get(space)||[]).sort().map((child,index)=>
        buildCloud(child,depth+1,depth===0?spaceColors[index%spaceColors.length]:color))
        .sort((a,b)=>b.radius-a.radius);
      if (!branches.length) return {nodes:own,radius:31*Math.sqrt(Math.max(0,own.length-1))+18};
      const clouds=own.length?[{nodes:own,radius:31*Math.sqrt(own.length-1)+18},...branches]:branches;
      const placed=packClouds(clouds,depth===0?138:48);
      const nodes=placed.flatMap(cloud=>cloud.nodes.map(item=>({...item,x:item.x+cloud.x,y:item.y+cloud.y})));
      let minX=Infinity,minY=Infinity,maxX=-Infinity,maxY=-Infinity;
      for (const item of nodes) {
        minX=Math.min(minX,item.x);maxX=Math.max(maxX,item.x);
        minY=Math.min(minY,item.y);maxY=Math.max(maxY,item.y);
      }
      const centerX=(minX+maxX)/2,centerY=(minY+maxY)/2;
      let radius=18;
      for (const item of nodes) {
        item.x-=centerX;item.y-=centerY;
        radius=Math.max(radius,Math.hypot(item.x,item.y)+18);
      }
      return {nodes,radius};
    }

    const roots=(children.get(scope)||[]).sort();
    const core=(entries.get(scope)||[]).find(node=>node.id==='space/'+scope||node.id==='index')
      || state.nodes.find(node=>node.id==='index');
    const direct=(entries.get(scope)||[]).filter(node=>node!==core);
    const hubRadius=Math.max(270,roots.length*54,35*Math.sqrt(direct.length));
    const placed=[];
    function position(node,x,y,centralHub=false) {
      node.x=x;node.y=y;node.centralHub=centralHub;
      node.z=centralHub?0:Math.sin(x*.018)*36+Math.cos(y*.018)*24;
    }
    const localRegion=roots.length===0 && core?.type==='space' ? {id:core.id,label:core.label} : null;
    if (core) {
      core.region=localRegion;
      position(core,0,0,true);
    }
    direct.forEach((node,index)=>{
      node.region=localRegion;
      const angle=index*goldenAngle;
      const radius=24*Math.sqrt(index+1);
      position(node,Math.cos(angle)*radius,Math.sin(angle)*radius);
    });
    roots.forEach((space,index)=>{
      const hub=entries.get(space).find(node=>node.type==='space');
      const color=spaceColors[index%spaceColors.length];
      const region=hub?{id:hub.id,label:hub.label,spaceColor:color}:null;
      const angle=index*2*Math.PI/roots.length-.72+Math.sin(index*1.9)*.145;
      const dx=Math.cos(angle),dy=Math.sin(angle);
      if (hub&&hub!==core) {
        hub.spaceColor=color;
        hub.region=region;
        const radius=hubRadius+Math.sin(index*2.3)*24;
        position(hub,dx*radius,dy*radius,true);
        entries.set(space,entries.get(space).filter(node=>node!==hub&&node!==core));
      }
      const cloud=buildCloud(space,1,color);
      if (!cloud.nodes.length) return;
      let distance=hubRadius+174+cloud.radius;
      while (placed.some(other=>Math.hypot(dx*distance-other.x,dy*distance-other.y)<cloud.radius+other.radius+68)) {
        distance+=35;
      }
      const x=dx*distance,y=dy*distance;
      placed.push({x,y,radius:cloud.radius});
      for (const item of cloud.nodes) {
        item.node.region=region;
        position(item.node,x+item.x,y+item.y);
      }
    });
  }

  function layout() {
    const r=rect();
    if (state.mode==='micro') {
      layoutMicro();
    } else {
      const center=state.nodes.find(node=>node.id==='index'||node.id==='space/'+state.visibleSpace);
      const satellites=state.nodes.filter(node=>node!==center);
      if (center) Object.assign(center,{x:0,y:0,z:0});
      const spacing=Math.max(42,Math.min(r.width,r.height)*.13);
      satellites.forEach((node,index)=>{
        const angle=index*Math.PI*(3-Math.sqrt(5));
        const radius=spacing*Math.sqrt(index+1);
        Object.assign(node,{x:Math.cos(angle)*radius,y:Math.sin(angle)*radius,z:Math.sin(angle)*65});
      });
    }
    state.nodes.forEach(node=>{
      node.vx=0;node.vy=0;node.vz=0;
      node.r=Math.max(4.5,5+Math.min(11,Math.sqrt(node.degree||1)*2)+(node.clusterSize||node.type==='space'?4:0));
    });
  }

  function fitGraph() {
    const nodes=visibleNodes();
    state.panX=0;state.panY=0;
    state.cameraDistance=state.mode==='micro'?1180:DEFAULTS.cameraDistance;
    if (!nodes.length) return;
    const r=rect();
    let maxX=0,maxY=0;
    for (const node of nodes) {
      maxX=Math.max(maxX,Math.abs(node.x));
      maxY=Math.max(maxY,Math.abs(node.y));
    }
    const width=2*maxX+60,height=2*maxY+60;
    state.zoom=clamp(Math.min((r.width-64)/width,(r.height-112)/height,1),MIN_ZOOM,1);
  }

  function applyMode(mode, { resetViewport = true, redraw = false } = {}) {
    mode = mode === 'micro' ? 'micro' : 'macro';
    if (!redraw && state.mode === mode && state.nodes.length) return;
    const selectedId = state.selected && state.selected.id;
    state.mode = mode;
    const graph = buildModeGraph(mode);
    state.nodes = graph.nodes;
    state.links = graph.links;
    layout();
    if (resetViewport) fitGraph();
    state.selected = selectedId ? state.nodes.find((node) => node.id === selectedId) || null : null;
    syncControlState();
    syncHistoryState(true);
    setStatus(graphStatus());
  }

  function displayOffset(node) {
    if (state.motion <= .001 || node === state.selected) return { x: 0, y: 0, z: 0 };
    const seed = [...node.id].reduce((sum, ch) => sum + ch.charCodeAt(0), 0);
    const t = state.frameCount * .022 + seed * .031;
    const amplitude = state.rendering === '3d' ? 10 : 8;
    return {
      x: Math.sin(t) * amplitude * state.motion,
      y: Math.cos(t * .83) * amplitude * .72 * state.motion,
      z: Math.sin(t * .61) * 44 * state.motion
    };
  }

  function project2d(node) {
    const off = displayOffset(node);
    node.displayX = node.x + off.x; node.displayY = node.y + off.y; node.displayZ = node.z + off.z;
    const p = worldToScreen(node.displayX, node.displayY);
    node.sx = p.x; node.sy = p.y; node.scale = state.zoom;
    return { x: p.x, y: p.y, scale: state.zoom, alpha: 1 };
  }

  const dollyScale=distance=>Math.pow(1180/distance,.78);
  const minCameraDistance=()=>Math.min(MIN_PERSPECTIVE_DEPTH,1180*Math.pow(state.zoom/3,1/.78));

  function effectiveZoom() {
    return state.zoom*(state.rendering==='3d'?dollyScale(state.cameraDistance):1);
  }
  function cameraAngles(animated=true) {
    if (!animated) return {yaw:state.cameraYaw,pitch:state.cameraPitch};
    const t=state.motionPhase;
    return {
      yaw:state.cameraYaw+Math.sin(t)*.025,
      pitch:state.cameraPitch+Math.cos(t*.7)*.018,
    };
  }

  function project3dPoint(x, y, z, animated) {
    const r=rect();
    const {yaw,pitch}=cameraAngles(animated);
    const x0=x*state.zoom;
    const y0=y*state.zoom;
    const z0=z*state.zoom;
    const x1 = x0 * Math.cos(yaw) - z0 * Math.sin(yaw);
    const z1 = x0 * Math.sin(yaw) + z0 * Math.cos(yaw);
    const y1 = y0 * Math.cos(pitch) - z1 * Math.sin(pitch);
    const z2 = y0 * Math.sin(pitch) + z1 * Math.cos(pitch);
    const depth = Math.max(MIN_PERSPECTIVE_DEPTH,state.cameraDistance);
    const persp = depth / Math.max(130, depth + z2);
    const dolly = dollyScale(state.cameraDistance);
    return {
      x:r.width/2+state.panX+x1*persp*dolly,
      y:r.height/2+state.panY+y1*persp*dolly,
      z:clamp(z2/900,-.98,.98),scale:clamp(persp,.45,2.4),
      alpha:clamp(1.05-z2/950,.34,1),
    };
  }

  function project3d(node) {
    const off=displayOffset(node);
    node.displayX=node.x+off.x;node.displayY=node.y+off.y;node.displayZ=node.z+off.z;
    const p=project3dPoint(node.displayX,node.displayY,node.displayZ,true);
    node.sx=p.x;node.sy=p.y;node.scale=p.scale;
    return p;
  }

  function dragPosition(point,node) {
    if (state.rendering==='2d') return screenToWorld(point);
    const r=rect();
    const depth=Math.max(MIN_PERSPECTIVE_DEPTH,state.cameraDistance),dolly=dollyScale(state.cameraDistance);
    const {yaw,pitch}=cameraAngles();
    const sy=Math.sin(yaw),cy=Math.cos(yaw),sp=Math.sin(pitch),cp=Math.cos(pitch);
    const px=(point.x-r.width/2-state.panX)/(depth*dolly);
    const py=(point.y-r.height/2-state.panY)/(depth*dolly);
    const ray=sy*px+cy*sp*py;
    const divisor=cy*cp-ray;
    if (Math.abs(divisor)<.05) return node;
    const depthAtPoint=(node.z*state.zoom+ray*depth)/divisor;
    const scale=Math.max(130,depth+depthAtPoint);
    return {
      x:(cy*px*scale+sy*(cp*depthAtPoint-sp*py*scale))/state.zoom,
      y:(cp*py*scale+sp*depthAtPoint)/state.zoom,
    };
  }

  function tick() {
    state.motion += (state.movementTarget - state.motion) * .055;
    if (state.movementTarget === 0 && state.motion < .003) state.motion = 0;
    state.motionPhase += 0.006 * state.motion;
  }

  function drawStars(r) {
    ctx.save();
    state.stars.forEach((star, i) => {
      const drift = state.motion * Math.sin((state.frameCount + i) * .012) * 1.8;
      ctx.globalAlpha = star.a * (.30 + state.motion * .35);
      ctx.fillStyle = i % 9 === 0 ? '#7dd3fc' : '#e5e7eb';
      ctx.beginPath(); ctx.arc((star.x + drift + r.width) % r.width, star.y, star.r, 0, Math.PI * 2); ctx.fill();
    });
    ctx.restore();
  }

  function clear2d(r, transparent = false) {
    ctx.clearRect(0, 0, r.width, r.height);
    if (transparent) return;
    ctx.fillStyle = '#000'; ctx.fillRect(0, 0, r.width, r.height);
  }

  function linkStyle(link, source, target) {
    if (link.source===state.hover?.id || link.target===state.hover?.id ||
        link.source===state.selected?.id || link.target===state.selected?.id) return 'focus';
    if (state.mode==='macro') return 'strong';
    if (link.kind==='space' && source.centralHub && target.centralHub) return 'strong';
    if (link.kind==='space' && source.centralHub && target.type==='space') return 'branch';
    if (state.showAllLinks) return source.workspace===target.workspace?'local':'distant';
    if (link.kind==='space') return source.type==='space' && target.type==='space' ? 'distant' : '';
    if (source.workspace===target.workspace) return 'local';
    return state.zoom>=.42 && state.cameraDistance<=2280 ? 'distant' : '';
  }

  const edgeOpacity={focus:.74,strong:.43,branch:.19,local:.13,distant:.045};
  function styleEdge(style) {
    ctx.strokeStyle=`rgba(197,175,232,${edgeOpacity[style]})`;
    ctx.lineWidth=style==='focus'?1.65:style==='strong'?1.1:.75;
  }

  function drawLinks(drawLink, points) {
    const map=byId();
    const focused=[];
    for (const link of state.links) {
      const ps=points.get(link.source),pt=points.get(link.target);
      if (!ps||!pt) continue;
      const source=map.get(link.source),target=map.get(link.target);
      const style=linkStyle(link,source,target);
      if (style==='focus') focused.push([source,target,link,style,ps,pt]);
      else if (style) drawLink(source,target,link,style,ps,pt);
    }
    for (const edge of focused) drawLink(...edge);
  }

  const nodeColor=node=>{
    if (node.id==='index') return colors.index;
    if (node.spaceColor && ['space','note'].includes(node.type)) return node.spaceColor;
    return colors[node.type] || node.spaceColor || colors.note;
  };
  const pointScale=p=>state.rendering==='3d'
    ? p.scale*dollyScale(state.cameraDistance)*Math.sqrt(Math.min(1,state.zoom))
    : clamp(p.scale,.09,1.8);
  const pointRadius=(node,p)=>Math.max(node.centralHub?5:node.type==='space'||node.type==='cluster'?3.2:1.5,node.r*pointScale(p));

  function draw2dLink(s, t, link, style, ps, pt) {
    const mx = (ps.x + pt.x) / 2; const my = (ps.y + pt.y) / 2;
    const dx = pt.x - ps.x; const dy = pt.y - ps.y;
    const len = Math.max(1, Math.hypot(dx, dy));
    const bend = clamp(len * .10, 12, 52) * (link.kind === 'cluster' ? .6 : 1);
    const cx = mx - (dy / len) * bend;
    const cy = my + (dx / len) * bend;
    styleEdge(style);
    ctx.beginPath(); ctx.moveTo(ps.x, ps.y); ctx.quadraticCurveTo(cx, cy, pt.x, pt.y); ctx.stroke();
  }

  function draw2dGraph(r) {
    glCanvas && glCanvas.classList.remove('active');
    clear2d(r, false);
    ctx.lineCap = 'round';
    const nodes=visibleNodes(),points=new Map(nodes.map(node=>[node.id,project2d(node)]));
    drawLinks(draw2dLink,points);
    nodes.forEach(node=>drawNode2d(node,points.get(node.id)));
    drawLabels(nodes,points,r);
  }

  function labelAlpha(node,zoom) {
    if (node===state.hover || node===state.selected) return 1;
    const zoomAlpha=clamp((zoom-NOTE_TITLE_ZOOM)/.56,0,1);
    const scaleAlpha=clamp((zoom-.24)/.60,0,1);
    return Math.max(zoomAlpha,scaleAlpha*.94);
  }

  function drawNode2d(node, p) {
    const color = toCss(nodeColor(node));
    const radius = pointRadius(node,p);
    const related = node === state.hover
    ctx.globalAlpha = node === state.selected || related ? 1 : .82;
    ctx.fillStyle = color; ctx.beginPath(); ctx.arc(p.x, p.y, radius, 0, Math.PI * 2); ctx.fill();
    ctx.globalAlpha = 1; ctx.strokeStyle = node === state.selected ? '#c5afe8' : (related ? '#f2efea' : '#181719'); ctx.lineWidth = node === state.selected || related ? 2 : 1; ctx.stroke();
    ctx.globalAlpha = 1;
  }

  function initWebGL() {
    try {
      if (!gl || gl.isContextLost()) return false;
      if (state.glProgram) return Boolean(state.glProgram);
      const vertex = `attribute vec3 a_position; attribute vec4 a_color; attribute float a_size; varying vec4 v_color; void main(){ gl_Position=vec4(a_position,1.0); gl_PointSize=a_size; v_color=a_color; }`;
      const fragment = `
        precision mediump float;
        varying vec4 v_color;
        void main() {
          vec2 p = gl_PointCoord * 2.0 - 1.0;
          float d = length(p);
          if (d >= 1.0) discard;
          float core = 1.0 - smoothstep(0.08, 0.38, d);
          float bloom = 0.28 * pow(1.0 - d, 2.0);
          float rays = 0.16 * exp(-24.0 * min(abs(p.x), abs(p.y))) * pow(1.0 - d, 1.7);
          vec3 light = mix(v_color.rgb, vec3(1.0), 0.78 * core);
          gl_FragColor = vec4(light, v_color.a * min(1.0, core + bloom + rays));
        }`;
      const compile = (type, source) => { const s = gl.createShader(type); gl.shaderSource(s, source); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || 'WebGL shader compile failed'); return s; };
      const program = gl.createProgram();
      gl.attachShader(program, compile(gl.VERTEX_SHADER, vertex)); gl.attachShader(program, compile(gl.FRAGMENT_SHADER, fragment)); gl.linkProgram(program);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) || 'WebGL program link failed');
      state.glProgram = program;
      state.glAttrs = { pos: gl.getAttribLocation(program, 'a_position'), color: gl.getAttribLocation(program, 'a_color'), size: gl.getAttribLocation(program, 'a_size') };
      state.glBuffers = { points: gl.createBuffer() };
      return true;
    } catch (error) {
      console.warn('WebGL unavailable; using projected 3D canvas fallback', error);
      state.glProgram = null; state.glAttrs = null; state.glBuffers = null;
      return false;
    }
  }

  function bindGlData(buffer, data) {
    const stride = 8 * 4;
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.DYNAMIC_DRAW);
    gl.vertexAttribPointer(state.glAttrs.pos, 3, gl.FLOAT, false, stride, 0); gl.enableVertexAttribArray(state.glAttrs.pos);
    gl.vertexAttribPointer(state.glAttrs.color, 4, gl.FLOAT, false, stride, 3 * 4); gl.enableVertexAttribArray(state.glAttrs.color);
    gl.vertexAttribPointer(state.glAttrs.size, 1, gl.FLOAT, false, stride, 7 * 4); gl.enableVertexAttribArray(state.glAttrs.size);
  }

  function clip(p, r) { return [(p.x / r.width) * 2 - 1, 1 - (p.y / r.height) * 2, p.z || 0]; }

  function drawCurved3dLink(s, t, link, style, ps, pt) {
    const mx = (ps.x + pt.x) / 2; const my = (ps.y + pt.y) / 2;
    const dx = pt.x - ps.x; const dy = pt.y - ps.y;
    const len = Math.max(1, Math.hypot(dx, dy));
    const depthBend = ((s.displayZ || 0) - (t.displayZ || 0)) * .10;
    const bend = clamp(len * .16 + Math.abs(depthBend), 22, 120);
    const cx = mx - (dy / len) * bend + Math.sin((s.displayZ || 0) * .01) * 16;
    const cy = my + (dx / len) * bend + Math.cos((t.displayZ || 0) * .01) * 16;
    styleEdge(style);
    ctx.beginPath(); ctx.moveTo(ps.x, ps.y); ctx.quadraticCurveTo(cx, cy, pt.x, pt.y); ctx.stroke();
  }

  function draw3dFallback(r) {
    glCanvas && glCanvas.classList.remove('active');
    clear2d(r, false);
    ctx.save(); ctx.lineCap = 'round';
    const nodes=visibleNodes(),points=new Map(nodes.map(node=>[node.id,project3d(node)]));
    drawLinks(drawCurved3dLink,points);
    for (const node of nodes) {
      const p=points.get(node.id),radius=pointRadius(node,p)*2.4;
      const [red,green,blue]=nodeColor(node).map(channel=>Math.round(channel*255));
      const halo=ctx.createRadialGradient(p.x,p.y,0,p.x,p.y,radius);
      halo.addColorStop(0,'#fff');
      halo.addColorStop(.22,`rgb(${red},${green},${blue})`);
      halo.addColorStop(.44,`rgba(${red},${green},${blue},.24)`);
      halo.addColorStop(1,`rgba(${red},${green},${blue},0)`);
      ctx.fillStyle=halo;ctx.beginPath();ctx.arc(p.x,p.y,radius,0,Math.PI*2);ctx.fill();
    }
    drawLabels(nodes,points,r);
    ctx.restore();
  }

  function draw3dGraph(r) {
    if (!initWebGL()) { draw3dFallback(r); return; }
    glCanvas.classList.add('active');
    clear2d(r, true);
    drawStars(r);
    gl.viewport(0, 0, glCanvas.width, glCanvas.height); gl.clearColor(0.015, 0.045, 0.045, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.useProgram(state.glProgram); gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

    ctx.save(); ctx.lineCap = 'round';
    const nodes=visibleNodes(),points=new Map(nodes.map(node=>[node.id,project3d(node)]));
    drawLinks(drawCurved3dLink,points);
    ctx.restore();

    const pointData = [];
    nodes.forEach((node) => {
      const p=points.get(node.id),col=nodeColor(node);
      const related = node === state.hover
      const c = [col[0], col[1], col[2], node === state.selected || related ? 1 : Math.min(1, p.alpha + .16)];
      pointData.push(...clip(p, r), ...c, pointRadius(node,p) * (window.devicePixelRatio || 1) * 4.8);
    });
    bindGlData(state.glBuffers.points, pointData); gl.drawArrays(gl.POINTS, 0, pointData.length / 8);
    drawLabels(nodes,points,r);
  }

  function fitLabel(node,limit) {
    const text=node.label||node.id;
    const font=ctx.font;
    if (node.labelFit?.limit===limit && node.labelFit.font===font && node.labelFit.text===text) return node.labelFit;
    let label=text,width=ctx.measureText(text).width;
    if (width>limit) {
      const chars=Array.from(text);
      let low=0,high=chars.length;
      while (low<high) {
        const middle=Math.ceil((low+high)/2);
        if (ctx.measureText(chars.slice(0,middle).join('')+'…').width<=limit) low=middle;
        else high=middle-1;
      }
      label=chars.slice(0,low).join('').trimEnd()+'…';
      width=ctx.measureText(label).width;
    }
    node.labelFit={font,text,limit,label,width};
    return node.labelFit;
  }

  const REGION_ANCHORS=[0,-.65,.65,-1.3,1.3];
  const labelLayout={key:'',nextCheck:0,lastFrame:0,notes:new Map(),regionAnchors:new Map()};
  let labelsSettleAt=0;

  function markLabelNavigation() {
    labelsSettleAt=performance.now()+160;
    state.hover=null;
  }

  const boxesOverlap=(a,b)=>a.left<b.right && a.right>b.left && a.top<b.bottom && a.bottom>b.top;

  function drawRegionLabels(nodes,points,r,alpha) {
    const regions=new Map();
    for (const node of nodes) {
      const region=state.mode==='micro'?node.region:node.type==='cluster'?node:null;
      if (!region) continue;
      if (!regions.has(region)) regions.set(region,[]);
      regions.get(region).push(node);
    }
    const size=clamp(r.width*.018,17,27);
    const placed=[];
    ctx.font=`${size}px monospace`;
    ctx.textAlign='center';
    ctx.globalAlpha=alpha;
    ctx.strokeStyle='#080b0c';
    ctx.lineWidth=4;
    ctx.lineJoin='round';
    const ordered=[...regions].sort((a,b)=>b[1].length-a[1].length);
    for (const [region,members] of ordered) {
      // The space hub is near the root. Anchor the name to its actual cluster.
      const cloud=members.length>1?members.filter(node=>node.id!==region.id):members;
      let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
      for (const member of cloud) {
        const p=points.get(member.id);
        left=Math.min(left,p.x);
        right=Math.max(right,p.x);
        top=Math.min(top,p.y-pointRadius(member,p));
        bottom=Math.max(bottom,p.y+pointRadius(member,p));
      }
      const center=(left+right)/2;
      if (center<0 || center>r.width || bottom<66 || top>r.height-48) continue;
      const {label,width}=fitLabel(region,Math.max(100,Math.min(300,r.width*.42)));
      const middle=(top+bottom+size)/2;
      const baselines=[top-8,middle,bottom+size+8,middle-size-14,middle+size+14];
      const anchors=REGION_ANCHORS.flatMap(offset=>baselines.map(baseline=>({
        x:clamp(center+width*offset,width/2+12,r.width-width/2-12),
        y:clamp(baseline,68+size,r.height-38),
      })));
      const oldAnchor=labelLayout.regionAnchors.get(region.id);
      const boxFor=({x,y})=>({id:region.id,left:x-width/2-7,right:x+width/2+7,top:y-size-5,bottom:y+5});
      const fits=anchor=>!placed.some(box=>boxesOverlap(boxFor(anchor),box));
      const index=oldAnchor!==undefined && fits(anchors[oldAnchor])?oldAnchor:anchors.findIndex(fits);
      if (index===-1) continue;
      labelLayout.regionAnchors.set(region.id,index);
      const {x,y}=anchors[index];
      placed.push(boxFor(anchors[index]));
      ctx.fillStyle=toCss(region.spaceColor || colors.cluster);
      ctx.strokeText(label,x,y);
      ctx.fillText(label,x,y);
    }
    return placed;
  }

  function noteLabelBox(node,p,r,labelWidth) {
    const y=p.y+pointRadius(node,p)+13;
    const left=p.x-labelWidth/2,right=p.x+labelWidth/2;
    const edge=clamp(Math.min(left-10,r.width-right-10,y-66,r.height-y-12)/38,0,1);
    return {y,left,right,edge};
  }

  function chooseNoteLabels(nodes,points,r,zoom,regionBounds,navigating,hover,selected,now) {
    const priority=node=>node===hover?4:node===selected?3:
      node.centralHub?2.5:['space','cluster','index'].includes(node.type)||node.id==='index'?2:1;
    const placed=[];
    // Preserve admitted labels when priorities match, even as other nodes enter the viewport.
    const retained=node=>labelLayout.notes.get(node.id)?.admitted?1:0;
    const candidates=nodes.filter(node=>{
      const p=points.get(node.id);
      if (p.x<10 || p.x>r.width-10 || p.y<28 || p.y>r.height-16) return false;
      if (node===hover || node===selected) return true;
      const current=labelLayout.notes.get(node.id);
      if (zoom<=NOTE_TITLE_ZOOM || (navigating && (!current?.admitted || current.opacity<=.01))) return false;
      return state.mode!=='micro' || priority(node)>1 || node.degree>1;
    }).sort((a,b)=>priority(b)-priority(a)||retained(b)-retained(a)||b.degree-a.degree||a.id.localeCompare(b.id));

    const next=new Map();
    let entering=0;
    const limit=Math.min(115,Math.max(16,Math.floor(r.width*r.height/9800)));
    for (const node of candidates) {
      if (next.size>=limit) break;
      const focused=node===hover || node===selected;
      const {label,width}=fitLabel(node,Math.min(r.width-20,focused?400:node.centralHub?245:214));
      const bounds=noteLabelBox(node,points.get(node.id),r,width);
      // Different entry and exit margins keep labels from fluttering near an edge.
      if (bounds.edge<(retained(node) ? .02 : .16)) continue;
      const box={left:bounds.left-8,right:bounds.right+8,top:bounds.y-19,bottom:bounds.y+7};
      if (!focused && regionBounds.some(region=>region.id===node.id || boxesOverlap(region,box))) continue;
      if (placed.some(other=>boxesOverlap(box,other))) continue;
      placed.push(box);
      const previous=labelLayout.notes.get(node.id);
      const showAfter=focused || reduceMotion.matches?now:previous?.showAfter ?? now+Math.min(entering++*12,144);
      next.set(node.id,{node,label,width,admitted:true,opacity:previous?.opacity||0,showAfter});
    }
    for (const [id,note] of labelLayout.notes) {
      if (!next.has(id) && points.has(id) && note.opacity>.01) next.set(id,{...note,admitted:false});
    }
    labelLayout.notes=next;
  }

  function drawLabels(nodes,points,r) {
    if (state.titleMode==='off') return;
    const now=performance.now();
    const key=[state.mode,state.rendering,state.visibleSpace,state.visibleType,r.width,r.height].join('|');
    if (labelLayout.key!==key) {
      labelLayout.key=key;
      labelLayout.notes.clear();
      labelLayout.regionAnchors.clear();
      labelLayout.nextCheck=0;
    }
    const zoom=effectiveZoom();
    const regionAlpha=clamp((REGION_TITLE_END-zoom)/(REGION_TITLE_END-NOTE_TITLE_ZOOM),0,1);
    const navigating=now<labelsSettleAt || Boolean(state.pointer?.moved || state.gesture);
    const hover=navigating?null:state.hover,selected=state.selected;
    const elapsed=clamp(now-labelLayout.lastFrame,8,45);
    labelLayout.lastFrame=now;

    ctx.save();
    const regionBounds=regionAlpha>.04?drawRegionLabels(nodes,points,r,regionAlpha):[];
    ctx.fillStyle='#e5e5e5';
    ctx.font='12px monospace';
    ctx.textAlign='center';
    if (now>=labelLayout.nextCheck || hover!==labelLayout.hover || selected!==labelLayout.selected ||
        navigating!==labelLayout.navigating) {
      chooseNoteLabels(nodes,points,r,zoom,regionBounds,navigating,hover,selected,now);
      labelLayout.nextCheck=now+90;
      labelLayout.hover=hover;
      labelLayout.selected=selected;
      labelLayout.navigating=navigating;
    }
    for (const [id,note] of labelLayout.notes) {
      const p=points.get(id);
      if (!p) continue;
      const {y,edge}=noteLabelBox(note.node,p,r,note.width);
      const target=note.admitted && now>=note.showAfter?labelAlpha(note.node,zoom):0;
      const duration=target>note.opacity?105:65;
      note.opacity=reduceMotion.matches?target:note.opacity+(target-note.opacity)*(1-Math.exp(-elapsed/duration));
      const alpha=note.opacity*edge;
      if (alpha>.01) {
        ctx.globalAlpha=alpha;
        ctx.fillText(note.label,p.x,y);
      }
      if (!note.admitted && note.opacity<=.01) labelLayout.notes.delete(id);
    }
    ctx.restore();
  }

  function draw() {
    const r = rect();
    if (state.nodes.some((node) => !Number.isFinite(node.x + node.y + node.z))) layout();
    if (state.rendering === '3d') draw3dGraph(r); else draw2dGraph(r);
  }

  function frame() {
    try {
      state.frameCount += 1;
      tick();
      draw();
    } catch (error) {
      console.warn('Mnemos graph frame recovered', error);
      if (state.rendering === '3d') draw3dFallback(rect());
    }
    requestAnimationFrame(frame);
  }

  function hitTest(point) {
    let match=null, nearest=Infinity;
    for (const node of visibleNodes()) {
      const distance=Math.hypot(node.sx-point.x,node.sy-point.y);
      if (distance<nearest && distance<=pointRadius(node,{scale:node.scale})+5) {
        match=node;nearest=distance;
      }
    }
    return match;
  }

  async function loadNodeBody(node, container) {
    if (!node.url || node.url === '#') return;
    if (node.type === 'attachment') { container.textContent = 'This file is attached to a Wiki note. Open it to view or download.'; return; }
    container.innerHTML = '<p class="detail-loading">Loading generated note…</p>';
    try {
      const response = await fetch(node.url);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const note = doc.querySelector('.markdown-note');
      if (!note) throw new Error('No note body found');
      note.querySelectorAll('a[href]').forEach((a) => a.setAttribute('href', new URL(a.getAttribute('href'), new URL(node.url, window.location.href)).href));
      container.innerHTML = ''; container.appendChild(note.cloneNode(true));
    } catch (error) {
      container.innerHTML = '<p class="detail-loading">Unable to load note content. Use the open note link.</p>'; console.warn(error);
    }
  }

  function bundleMarkup(node) {
    if (!node.bundle || !node.bundle.length) return '';
    const items = node.bundle.map((item) => `<li><a href="${graphReturnHref(item.url || '#')}">${escapeHtml(item.label || item.id)}</a><span>${escapeHtml(item.type || 'note')} · ${escapeHtml(item.path || item.id)}</span></li>`).join('');
    return `<div class="bundle-list"><h4>Bundled notes</h4><ul>${items}</ul></div>`;
  }

  function escapeHtml(value) {
    return String(value || '').replace(/[&<>'"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[ch]));
  }

  function updateDetail(node) {
    if (!detail) return;
    detail.textContent = ''; detail.classList.toggle('open', Boolean(node));
    if (!node) return;
    const card = document.createElement('article'); card.className = `card type-${node.type || 'note'}`;
    const url = node.url || '#';
    card.innerHTML = `<button class="detail-close" type="button" aria-label="Close">Close</button><div class="kicker"></div><h3></h3><p class="muted"></p><div class="card-actions"></div><div class="detail-body"></div>`;
    card.querySelector('.kicker').textContent = `${node.type || 'note'} · ${node.path || node.id}`;
    card.querySelector('h3').textContent = node.label || node.id;
    card.querySelector('p').textContent = node.summary || 'No summary available.';
    if (url && url !== '#') card.querySelector('.card-actions').innerHTML = `<a class="pill active" href="${graphReturnHref(url)}">${node.type === 'attachment' ? 'open file' : ['space','cluster'].includes(node.type)?'Open space in Library':'open note'}</a>`;
    if (['cluster','space'].includes(node.type) && node.workspace && node.workspace!==state.visibleSpace) {
      const enter=document.createElement('button');
      enter.type='button';
      enter.className='pill active';
      enter.textContent='Explore '+node.label;
      enter.onclick=()=>{
        selectSpace(node.workspace, state.allNodes.some(n=>n.type==='space'&&n.parent===node.workspace)?'macro':'micro');
        document.getElementById('graph-overview').focus();
      };
      card.querySelector('.card-actions').append(enter);
    }
    card.querySelector('.detail-close').addEventListener('click', () => { state.selected = null; updateDetail(null); syncHistoryState(true); });
    detail.appendChild(card);
    const body = card.querySelector('.detail-body');
    if (node.bundle && node.bundle.length) body.innerHTML = bundleMarkup(node);
    else if (!['space','cluster'].includes(node.type))loadNodeBody(node, body);
  }

  function zoomAt(point, nextZoom) {
    const before = screenToWorld(point);
    state.zoom = clamp(nextZoom, MIN_ZOOM, 5.5);
    const r = rect();
    state.panX = point.x - r.width / 2 - before.x * state.zoom;
    state.panY = point.y - r.height / 2 - before.y * state.zoom;
  }

  function centerOn(id = 'index') {
    const node = state.nodes.find((n) => n.id === id) || state.allNodes.find((n) => n.id === id);
    if (!node) return;
    state.panX = -(node.x || 0) * state.zoom;
    state.panY = -(node.y || 0) * state.zoom;
  }

  let updateGraphNavigation = () => {};
  function selectSpace(space, mode=state.mode) {
    state.visibleSpace=space;
    state.selected=null;
    updateDetail(null);
    refreshFilters();
    applyMode(mode,{redraw:true});
    draw();
  }
  function installGraphNavigation(toolbar) {
    const overview=document.createElement('button');
    overview.id='graph-overview';
    overview.type='button';
    overview.className='pill';
    overview.textContent='All spaces';
    overview.hidden=true;
    overview.onclick=()=>{selectSpace('all','macro');toolbar.querySelector('.graph-browse-trigger').focus()};
    toolbar.append(overview);
    const summary = document.createElement('span');
    summary.className = 'pill graph-active-filters';
    toolbar.append(summary);
    const options = document.createElement('details');
    options.className = 'control-box graph-view-options';
    const label = document.createElement('summary');
    label.className = 'pill';
    label.textContent = 'View options';
    const controls = document.createElement('div');
    controls.className = 'graph-option-items';
    for (const control of [layoutControls,renderingControls,movementControls,titleControls]) {
      if (control) controls.append(control);
    }
    const fit=document.createElement('button');
    fit.type='button';fit.className='pill';fit.textContent='Fit graph';
    fit.onclick=()=>{fitGraph();syncHistoryState(true);draw()};
    const links=document.createElement('button');
    links.id='graph-all-links';links.type='button';links.className='pill';links.textContent='Show all links';
    links.onclick=()=>{
      state.showAllLinks=!state.showAllLinks;
      syncControlState();syncHistoryState(true);draw();
    };
    controls.append(fit,links);
    options.append(label,controls);
    toolbar.append(options);
    const trigger=document.createElement('button');
    trigger.type='button';
    trigger.className='pill';
    trigger.classList.add('graph-browse-trigger');
    trigger.textContent='Browse nodes';
    const dialog=document.createElement('dialog');
    dialog.className='graph-node-dialog';
    dialog.setAttribute('aria-label','Browse graph nodes');
    const heading=document.createElement('h2');
    heading.textContent='Graph nodes';
    const query=document.createElement('input');
    query.type='search';
    query.placeholder='Find visible nodes';
    query.setAttribute('aria-label','Find visible nodes');
    const results=document.createElement('ul');
    const status=document.createElement('p');
    status.setAttribute('role','status');
    const close=document.createElement('button');
    close.type='button';
    close.className='pill';
    close.textContent='Close';
    dialog.append(heading,query,status,results,close);
    document.body.append(dialog);
    toolbar.prepend(trigger);
    function drawResults() {
      const term=query.value.trim().toLocaleLowerCase();
      const visible=visibleNodes();
      const matched=visible.filter(node=>String(node.label||node.id).toLocaleLowerCase().includes(term))
       .sort((a,b)=>String(a.label||a.id).localeCompare(String(b.label||b.id)));
      results.replaceChildren();
      for (const node of matched) {
        const entry=document.createElement('li');
        const button=document.createElement('button');
        button.type='button';
        button.className='pill';
        button.textContent=(node.label||node.id)+' · '+(node.type||'note');
        button.onclick=()=>{
          dialog.close();
          state.selected=node;
          updateDetail(node);
          detail?.querySelector('.detail-close')?.focus();
          detail?.querySelector('.detail-close')?.addEventListener('click',()=>trigger.focus(),{once:true});
        };
        entry.append(button);results.append(entry);
      }
      status.textContent=matched.length?matched.length+' matching nodes':'No nodes match.';
    }
    updateGraphNavigation=()=>{
      overview.hidden=state.visibleSpace==='all';
      const selected=state.allNodes.find(node=>node.type==='space'&&node.workspace===state.visibleSpace);
      const label=selected?.label||'All spaces';
      const hasNotes=visibleNodes().some(node=>node.id!=='index'&&node.type!=='space');
      summary.textContent=label+' · '+(state.visibleType==='all'?'All types':state.visibleType)+(hasNotes?'':' · No notes');
      if(dialog.open)drawResults();
    };
    trigger.onclick=()=>{dialog.showModal();drawResults();query.focus()};
    close.onclick=()=>dialog.close();
    dialog.addEventListener('close',()=>{
      if(!detail?.contains(document.activeElement))trigger.focus();
    });
    query.addEventListener('input',drawResults);
  }

  function bindControls() {
    reduceMotion.addEventListener('change', ({matches})=>{
      if (!matches) return;
      state.movementTarget = state.motion = 0;
      syncControlState();
      syncHistoryState(true);
    });
    const graphTools = document.querySelector('.graph-control-panel');
    if (graphTools) {
      const search = document.createElement('a');
      search.className = 'pill';
      search.href = '/?search=1';
      search.textContent = 'Search';
      search.setAttribute('aria-keyshortcuts', 'Meta+K Control+K');
      graphTools.prepend(search);
      installGraphNavigation(graphTools);
      document.addEventListener('keydown', (event) => {
        if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
          event.preventDefault();
          location.assign(search.href);
        }
      });
    }

    if (filterToggle && filterPopover) {
      filterToggle.addEventListener('click', (event) => {
        event.stopPropagation();
        const open = !filterPopover.classList.contains('open');
        filterPopover.classList.toggle('open', open);
        filterToggle.setAttribute('aria-expanded', String(open));
      });
      document.addEventListener('click', (event) => {
        if (!filterPopover.contains(event.target)) {
          filterPopover.classList.remove('open'); filterToggle.setAttribute('aria-expanded', 'false');
        }
      });
    }
    if (filters) filters.addEventListener('click', (event) => {
      const button=event.target.closest('button');if(!button)return;event.stopPropagation();
      if(button.dataset.type!==undefined)state.visibleType=button.dataset.type||'all';
      if(button.dataset.space!==undefined)selectSpace(button.dataset.space||'all');
      syncControlState();syncHistoryState(true);setStatus(graphStatus());
    });
    if (layoutControls) layoutControls.querySelectorAll('[data-layout]').forEach((button) => button.addEventListener('click', () => {
      applyMode(button.dataset.layout || 'macro');
    }));
    if (renderingControls) renderingControls.querySelectorAll('[data-rendering]').forEach((button) => button.addEventListener('click', () => {
      state.rendering = button.dataset.rendering || '2d';
      draw();
      syncControlState();
      syncHistoryState(true);
      setStatus(graphStatus());
    }));
    if (movementControls) movementControls.querySelectorAll('[data-movement]').forEach((button) => button.addEventListener('click', () => {
      state.movementTarget = (button.dataset.movement || 'on') === 'on' ? 1 : 0;
      syncControlState();
      syncHistoryState(true);
      setStatus(graphStatus(`Movement ${state.movementTarget ? 'ON' : 'OFF'} · ${state.mode.toUpperCase()} · ${state.rendering.toUpperCase()} · TITLES ${state.titleMode.toUpperCase()}`));
    }));
    if (titleControls) titleControls.querySelectorAll('[data-titles]').forEach((button) => button.addEventListener('click', () => {
      state.titleMode = (button.dataset.titles || 'on') === 'off' ? 'off' : 'on';
      labelLayout.key='';
      draw();
      syncControlState();
      syncHistoryState(true);
      setStatus(graphStatus(`Titles ${state.titleMode.toUpperCase()} · ${state.mode.toUpperCase()} · ${state.rendering.toUpperCase()}`));
    }));
    if (brand) brand.addEventListener('click', () => {
      state.selected = null;
      updateDetail(null);
      state.visibleSpace='all'; refreshFilters();
      state.visibleType = DEFAULTS.visibleType;
      state.rendering = DEFAULTS.rendering;
      state.movementTarget = reduceMotion.matches ? 0 : DEFAULTS.movementTarget;
      state.motion = DEFAULTS.motion;
      state.titleMode = DEFAULTS.titleMode;
      state.showAllLinks=false;
      state.zoom = DEFAULTS.zoom;
      state.panX = DEFAULTS.panX;
      state.panY = DEFAULTS.panY;
      state.cameraYaw = DEFAULTS.cameraYaw;
      state.cameraPitch = DEFAULTS.cameraPitch;
      state.cameraDistance = DEFAULTS.cameraDistance;
      state.motionPhase = DEFAULTS.motionPhase;
      syncControlState();
      applyMode(DEFAULTS.mode,{redraw:true});
      syncHistoryState(false);
      setStatus(graphStatus('Centered graph on Mnemos'));
    });
  }

  canvas.addEventListener('pointerdown', (event) => {
    try { canvas.setPointerCapture?.(event.pointerId); } catch (_error) { /* synthetic/non-active pointer events cannot be captured */ }
    const point = canvasPoint(event); const hit = hitTest(point);
    state.activePointers.set(event.pointerId, { x: point.x, y: point.y, clientX: event.clientX, clientY: event.clientY });
    if (state.activePointers.size === 2) {
      const pts = [...state.activePointers.values()];
      const mid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
      state.gesture = { startDistance: Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y), startZoom: state.zoom, startCameraDistance: state.cameraDistance, lastMid: mid };
      state.pointer = null;
      return;
    }
    state.pointer = { id: event.pointerId, node: hit, downX: point.x, downY: point.y, lastX: point.x, lastY: point.y, moved: false, draggingNode: false, panning: false };
  });

  canvas.addEventListener('pointermove', (event) => {
    const point = canvasPoint(event);
    if (state.activePointers.has(event.pointerId)) state.activePointers.set(event.pointerId, { x: point.x, y: point.y, clientX: event.clientX, clientY: event.clientY });
    if (state.activePointers.size === 2 && state.gesture) {
      markLabelNavigation();
      const pts = [...state.activePointers.values()];
      const mid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
      const distance = Math.max(1, Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y));
      state.panX += mid.x - state.gesture.lastMid.x;
      state.panY += mid.y - state.gesture.lastMid.y;
      if (state.rendering === '3d') {
        state.cameraDistance = clamp(state.gesture.startCameraDistance / (distance / Math.max(1, state.gesture.startDistance)), minCameraDistance(), MAX_CAMERA_DISTANCE);
      } else {
        zoomAt(mid, state.gesture.startZoom * (distance / Math.max(1, state.gesture.startDistance)));
      }
      state.gesture.lastMid = mid;
      return;
    }
    if (!state.pointer || state.pointer.id !== event.pointerId) {
      if (performance.now()>=labelsSettleAt) state.hover = hitTest(point);
      return;
    }
    const dxTotal = point.x - state.pointer.downX; const dyTotal = point.y - state.pointer.downY;
    const dx = point.x - state.pointer.lastX; const dy = point.y - state.pointer.lastY;
    if (Math.hypot(dxTotal, dyTotal) > 5) state.pointer.moved = true;
    if (state.pointer.moved) markLabelNavigation();
    if (state.pointer.node && state.pointer.moved) {
      state.pointer.draggingNode = true;
      const world = dragPosition(point,state.pointer.node);
      state.pointer.node.x = world.x; state.pointer.node.y = world.y;
      state.pointer.node.dragged=true;
      state.pointer.node.vx = 0; state.pointer.node.vy = 0; state.pointer.node.vz = 0;
    } else if (!state.pointer.node && state.pointer.moved) {
      state.pointer.panning = true;
      if (state.rendering === '3d') {
        state.cameraYaw += dx * 0.008;
        state.cameraPitch = clamp(state.cameraPitch + dy * 0.006, -1.18, 1.18);
      } else {
        state.panX += dx; state.panY += dy;
      }
    }
    state.pointer.lastX = point.x; state.pointer.lastY = point.y;
  });

  function endPointer(event) {
    const pointer = state.pointer;
    if (pointer && pointer.id === event.pointerId && pointer.node && !pointer.moved) {
      state.selected = pointer.node;
      updateDetail(pointer.node);
      if (state.mode === 'micro') applyMode('micro');
      syncHistoryState(true);
    }
    state.activePointers.delete(event.pointerId);
    if (state.activePointers.size < 2) state.gesture = null;
    if (pointer && pointer.id === event.pointerId) state.pointer = null;
  }
  ['pointerup', 'pointercancel', 'pointerleave'].forEach((name) => canvas.addEventListener(name, endPointer));

  canvas.addEventListener('pointerleave', () => { state.hover=null; });
  canvas.addEventListener('mousemove', (event) => {
    if (state.pointer || state.activePointers.size || performance.now()<labelsSettleAt) return;
    state.hover = hitTest(canvasPoint(event));
  });
  canvas.addEventListener('wheel', (event) => {
    event.preventDefault();
    if (!event.deltaY) return;
    markLabelNavigation();
    const point = canvasPoint(event);
    if (state.rendering === '3d') {
      state.cameraDistance = clamp(state.cameraDistance * (event.deltaY > 0 ? 1.10 : 0.90), minCameraDistance(), MAX_CAMERA_DISTANCE);
    } else {
      zoomAt(point, state.zoom * (event.deltaY > 0 ? .90 : 1.11));
    }
    syncHistoryState(true);
  }, { passive: false });

  function refreshFilters() {
    if(!filters)return;filters.replaceChildren();
    const heading=(label)=>{const p=document.createElement('div');p.className='control-label';p.textContent=label;filters.append(p)};
    const add=(label,key,value,count)=>{const b=document.createElement('button');b.className='pill';b.dataset[key]=value;b.textContent=label+(count===undefined?'':` · ${count}`);filters.append(b)};
    heading('Spaces');add('All spaces','space','all');
    const selected=state.visibleSpace==='all'?null:state.visibleSpace;
    const current=state.allNodes.find(n=>n.type==='space'&&n.workspace===selected);
    if(current?.parent)add('↑ '+(state.allNodes.find(n=>n.id==='space/'+current.parent)?.label||'Parent'),'space',current.parent);
    if(current)add(current.label,'space',current.workspace);
    state.allNodes.filter(n=>n.type==='space'&&(n.parent||null)===selected).forEach(n=>add(n.label,'space',n.workspace));
    heading('Types');add('All types','type','all');const counts=new Map();state.allNodes.filter(n=>n.type!=='space'&&n.id!=='index'&&(state.visibleSpace==='all'||withinSpace(n.workspace,state.visibleSpace))).forEach(n=>counts.set(n.type||'note',(counts.get(n.type||'note')||0)+1));if(state.visibleType!=='all'&&!counts.has(state.visibleType))state.visibleType='all';[...counts.entries()].sort(([a],[b])=>a.localeCompare(b)).forEach(([type,count])=>add(type,'type',type,count));syncControlState();
  }
  let lastGraph='';
  function acceptGraph(graph){
    const signature=JSON.stringify([graph.nodes,graph.links]);if(signature===lastGraph)return;lastGraph=signature;
    const positions=new Map(state.nodes.filter(n=>n.dragged).map(n=>[n.id,{x:n.x,y:n.y,z:n.z,dragged:true}]));
    const initialFit=!state.started&&!new URL(location.href).searchParams.has('zoom');
    state.allLinks=(graph.links||[]).map(l=>({source:l.source,target:l.target,kind:l.kind||'wikilink'}));
    const degrees=degreesFor(state.allLinks);
    state.allNodes=(graph.nodes||[]).map(n=>transformNode(n,{degree:degrees.get(n.id)||0}));
    if(state.visibleSpace!=='all'&&!state.allNodes.some(n=>n.type==='space'&&n.workspace===state.visibleSpace))state.visibleSpace='all';
    spaceParents=new Map(state.allNodes.filter(n=>n.type==='space').map(n=>[n.workspace,n.parent]));
    refreshFilters();
    applyMode(state.mode,{resetViewport:initialFit,redraw:true});
    for(const node of state.nodes)if(positions.has(node.id))Object.assign(node,positions.get(node.id));
    const stats=document.querySelectorAll('.graph-stats .pill');
    if(stats[0])stats[0].textContent=`${graph.stats?.notes||0} notes`;
    if(stats[1])stats[1].textContent=`${graph.stats?.links||0} links`;
    draw();
    if(!state.started){state.started=true;requestAnimationFrame(frame)}
  }
  let graphTag = '';
  let graphRequestPending = false;
  async function refreshGraph() {
    if (document.hidden || graphRequestPending) return;
    graphRequestPending = true;
    try {
      const headers = graphTag ? {'If-None-Match': graphTag} : {};
      let response = await fetch('/wiki-editor/api/graph', {cache: 'no-store', headers});
      if (response.status === 304) return;
      if (!response.ok) {
        graphTag = '';
        // Keep the last good graph through transient rebuild or network failures.
        if (state.started) return;
        response = await fetch('assets/graph.json', {cache: 'no-store'});
        if (!response.ok) throw Error('Graph unavailable');
        acceptGraph(await response.json());
        return;
      }
      acceptGraph(await response.json());
      graphTag = response.headers.get('ETag') || '';
    } catch (error) {
      if (!state.started) {
        console.warn(error);
        setStatus('Graph unavailable; retrying…');
      }
    } finally {
      graphRequestPending = false;
    }
  }
  setStatus('Loading graph data…');applyInitialUrlState();resize();bindControls();syncControlState();refreshGraph();setInterval(refreshGraph,5000);
  document.addEventListener('visibilitychange',refreshGraph);
  document.fonts?.ready.then(()=>{for (const node of state.nodes) {
    node.labelFit=null;
    if (node.region) node.region.labelFit=null;
  }});
  window.addEventListener('resize', () => { resize(); layout(); draw(); });
})();
