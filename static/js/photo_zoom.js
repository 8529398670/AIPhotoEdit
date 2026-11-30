// Zoom and pan on the photo (photo.js). The frame (#photo-frame: the image,
// the face boxes and the Add a person overlay) is scaled and moved with a CSS
// transform inside the stage, so everything on it stays in the image's own
// fractions: PhotoInsert.spot reads the transformed rect.
//
// - Wheel (or trackpad pinch) zooms around the pointer; the buttons zoom
//   around the middle; Reset goes back to the whole photo.
// - Drag pans while zoomed in. While a box is being marked for Add a person
//   a plain drag draws the box, so pan by holding Space, or with the middle
//   or right mouse button.
// - Two fingers pinch and pan on a touch screen.
// - Keys: + and - zoom, 0 resets (not while typing).
const PhotoZoom = {
  MIN: 1,
  MAX: 8,
  STEP: 1.25,
  scale: 1,
  x: 0,
  y: 0,
  space: false,
  // pointerId -> { x , y } for every pointer down on the stage.
  pointers: new Map(),
  pan: null,
  pinch: null,
  // Set when a press moved the photo, so the click that follows is dropped.
  moved: false,
  photoId: null,

  init() {
    const stage = Dom.get( "photo-stage" );
    if ( !stage ) return;
    Dom.onPress( Dom.get( "photo-zoom-in" ) , () => this.zoomBy( this.STEP ) );
    Dom.onPress( Dom.get( "photo-zoom-out" ) , () => this.zoomBy( 1 / this.STEP ) );
    Dom.onPress( Dom.get( "photo-zoom-reset" ) , () => this.reset() );
    stage.addEventListener( "wheel" , ( event ) => this.wheel( event ) , { passive: false } );
    // Capture, so a pan is decided before the overlay starts drawing a box.
    stage.addEventListener( "pointerdown" , ( event ) => this.down( event ) , true );
    stage.addEventListener( "pointermove" , ( event ) => this.move( event ) , true );
    stage.addEventListener( "pointerup" , ( event ) => this.up( event ) , true );
    stage.addEventListener( "pointercancel" , ( event ) => this.up( event ) , true );
    stage.addEventListener( "click" , ( event ) => {
      if ( !this.moved || event.target.closest( ".photo-zoom-tools" ) ) return;
      this.moved = false;
      event.preventDefault();
      event.stopPropagation();
    } , true );
    stage.addEventListener( "contextmenu" , ( event ) => { if ( this.scale > 1 ) event.preventDefault(); } );
    window.addEventListener( "keydown" , ( event ) => this.key( event , true ) );
    window.addEventListener( "keyup" , ( event ) => this.key( event , false ) );
    window.addEventListener( "blur" , () => { this.space = false; this.paintCursor(); } );
    window.addEventListener( "resize" , () => this.apply() );
    // A version of another size keeps the zoom but must stay in bounds.
    Dom.get( "photo-image" ).addEventListener( "load" , () => this.apply() );
  },

  // Photo calls this whenever the version shown changes. Looking at another
  // version of the same photo keeps the zoom, to compare the same spot; a
  // different photo starts whole.
  shown( photo ) {
    if ( photo.id === this.photoId ) return;
    this.photoId = photo.id;
    this.reset();
  },

  onPhotoScreen() {
    const stage = Dom.get( "photo-stage" );
    return Boolean( stage && stage.offsetParent !== null );
  },

  typing( event ) {
    const target = event.target;
    return Boolean( target && ( target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test( target.tagName ) ) );
  },

  key( event , pressed ) {
    if ( !this.onPhotoScreen() || this.typing( event ) ) return;
    if ( event.code === "Space" ) {
      if ( pressed ) event.preventDefault();
      this.space = pressed;
      this.paintCursor();
      return;
    }
    if ( !pressed || event.ctrlKey || event.metaKey || event.altKey ) return;
    if ( event.key === "+" || event.key === "=" ) this.zoomBy( this.STEP );
    else if ( event.key === "-" || event.key === "_" ) this.zoomBy( 1 / this.STEP );
    else if ( event.key === "0" ) this.reset();
    else return;
    event.preventDefault();
  },

  // Where on the stage a client point is, from the stage's centre.
  fromCentre( clientX , clientY ) {
    const rect = Dom.get( "photo-stage" ).getBoundingClientRect();
    return { x: clientX - rect.left - rect.width / 2 , y: clientY - rect.top - rect.height / 2 };
  },

  // Zoom to scale keeping the stage point at (cx, cy) from the centre still.
  zoomTo( scale , cx = 0 , cy = 0 ) {
    const next = Math.min( this.MAX , Math.max( this.MIN , scale ) );
    const ratio = next / this.scale;
    this.x = cx - ( cx - this.x ) * ratio;
    this.y = cy - ( cy - this.y ) * ratio;
    this.scale = next;
    this.apply();
  },

  zoomBy( factor , cx = 0 , cy = 0 ) {
    this.zoomTo( this.scale * factor , cx , cy );
  },

  reset() {
    this.scale = 1;
    this.x = 0;
    this.y = 0;
    this.apply();
  },

  wheel( event ) {
    if ( event.target.closest( ".photo-zoom-tools" ) ) return;
    // Trackpad pinch arrives as a wheel with ctrlKey and small deltas.
    const delta = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
    // Scrolling down over the whole photo still scrolls the page.
    if ( this.scale === 1 && delta > 0 ) return;
    event.preventDefault();
    const at = this.fromCentre( event.clientX , event.clientY );
    this.zoomBy( Math.exp( -delta * ( event.ctrlKey ? 0.01 : 0.002 ) ) , at.x , at.y );
  },

  // Whether a press on the stage should pan rather than reach the photo.
  pans( event ) {
    if ( event.button === 1 || event.button === 2 ) return this.scale > 1;
    if ( event.button !== 0 ) return false;
    if ( this.space ) return true;
    const marking = typeof PhotoInsert !== "undefined" && PhotoInsert.on;
    return this.scale > 1 && !marking && event.pointerType !== "touch";
  },

  down( event ) {
    this.moved = false;
    if ( event.target.closest( ".photo-zoom-tools" ) ) return;
    this.pointers.set( event.pointerId , { x: event.clientX , y: event.clientY } );
    if ( this.pointers.size === 2 ) {
      // Two fingers: pinch, whatever one finger had started.
      const [ a , b ] = [ ...this.pointers.values() ];
      this.pan = null;
      this.pinch = { distance: Math.hypot( a.x - b.x , a.y - b.y ) , scale: this.scale , mid: this.mid( a , b ) , x: this.x , y: this.y };
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    // One finger on a zoomed photo pans unless a box is being marked.
    const touchPan = event.pointerType === "touch" && this.scale > 1 && !( typeof PhotoInsert !== "undefined" && PhotoInsert.on );
    if ( !this.pans( event ) && !touchPan ) return;
    event.preventDefault();
    event.stopPropagation();
    this.moved = false;
    this.pan = { from: { x: event.clientX , y: event.clientY } , x: this.x , y: this.y };
    Dom.get( "photo-stage" ).setPointerCapture( event.pointerId );
    this.paintCursor();
  },

  mid( a , b ) {
    return this.fromCentre( ( a.x + b.x ) / 2 , ( a.y + b.y ) / 2 );
  },

  move( event ) {
    if ( !this.pointers.has( event.pointerId ) ) return;
    this.pointers.set( event.pointerId , { x: event.clientX , y: event.clientY } );
    if ( this.pinch && this.pointers.size >= 2 ) {
      const [ a , b ] = [ ...this.pointers.values() ];
      const pinch = this.pinch;
      const scale = Math.min( this.MAX , Math.max( this.MIN , pinch.scale * Math.hypot( a.x - b.x , a.y - b.y ) / ( pinch.distance || 1 ) ) );
      const mid = this.mid( a , b );
      // The point under the fingers' first midpoint follows the midpoint.
      const ratio = scale / pinch.scale;
      this.scale = scale;
      this.x = mid.x - ( pinch.mid.x - pinch.x ) * ratio;
      this.y = mid.y - ( pinch.mid.y - pinch.y ) * ratio;
      this.moved = true;
      this.apply();
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if ( !this.pan ) return;
    const dx = event.clientX - this.pan.from.x;
    const dy = event.clientY - this.pan.from.y;
    if ( Math.abs( dx ) + Math.abs( dy ) > 3 ) this.moved = true;
    this.x = this.pan.x + dx;
    this.y = this.pan.y + dy;
    this.apply();
    event.preventDefault();
    event.stopPropagation();
  },

  up( event ) {
    this.pointers.delete( event.pointerId );
    const handled = Boolean( this.pan || this.pinch );
    if ( this.pointers.size < 2 ) this.pinch = null;
    if ( this.pan ) this.pan = null;
    if ( handled ) {
      event.stopPropagation();
      this.paintCursor();
      // The click a pan ends with is dropped; one that never comes must not
      // swallow the next real click.
      setTimeout( () => { this.moved = false; } , 0 );
    }
  },

  // Keeps the photo covering the stage: it can't be pushed off past its edge.
  bound() {
    const stage = Dom.get( "photo-stage" );
    const frame = Dom.get( "photo-frame" );
    const maxX = Math.max( 0 , ( frame.offsetWidth * this.scale - stage.clientWidth ) / 2 );
    const maxY = Math.max( 0 , ( frame.offsetHeight * this.scale - stage.clientHeight ) / 2 );
    this.x = Math.min( maxX , Math.max( -maxX , this.x ) );
    this.y = Math.min( maxY , Math.max( -maxY , this.y ) );
  },

  apply() {
    const frame = Dom.get( "photo-frame" );
    if ( !frame ) return;
    if ( this.scale <= 1 ) {
      this.scale = 1;
      this.x = 0;
      this.y = 0;
    } else {
      this.bound();
    }
    frame.style.transform = this.scale === 1 ? "" : "translate(" + this.x + "px, " + this.y + "px) scale(" + this.scale + ")";
    Dom.get( "photo-stage" ).classList.toggle( "zoomed" , this.scale > 1 );
    Dom.get( "photo-zoom-reset" ).disabled = this.scale === 1;
    Dom.get( "photo-zoom-out" ).disabled = this.scale === 1;
    Dom.get( "photo-zoom-in" ).disabled = this.scale >= this.MAX;
    Dom.text( Dom.get( "photo-zoom-level" ) , Math.round( this.scale * 100 ) + "%" );
    this.paintCursor();
  },

  paintCursor() {
    const stage = Dom.get( "photo-stage" );
    if ( !stage ) return;
    stage.classList.toggle( "panning" , Boolean( this.pan ) );
    stage.classList.toggle( "pan-ready" , !this.pan && ( this.space || ( this.scale > 1 && !( typeof PhotoInsert !== "undefined" && PhotoInsert.on ) ) ) );
  },
};
