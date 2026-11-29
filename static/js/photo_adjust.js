// Crop, rotate, flip and resize, done in the browser with Cropper.js
// (/vendor/cropper.min.js) and saved as a new version. It takes the place of
// the photo while it is open; Cancel or leaving the screen puts it back.
//
// The result is drawn at full resolution from the version's own image, then
// handed to onSave as a blob with what was done (the "adjust" the server keeps
// to describe the version).
const PhotoAdjust = {
  cropper: null,
  version: null,
  onSave: null,
  rotation: 0,
  flipX: 1,
  flipY: 1,
  // Longer sides offered for Resize, when smaller than the crop.
  edges: [ 3840 , 2560 , 2048 , 1600 , 1280 , 1080 , 800 ],

  init() {
    Dom.all( "[data-aspect]" , Dom.get( "photo-adjust" ) ).forEach( ( button ) => {
      button.addEventListener( "click" , () => this.aspect( button ) );
    } );
    Dom.get( "photo-rotate-left" ).addEventListener( "click" , () => this.rotate( -90 ) );
    Dom.get( "photo-rotate-right" ).addEventListener( "click" , () => this.rotate( 90 ) );
    Dom.get( "photo-flip-h" ).addEventListener( "click" , () => this.flip( "x" ) );
    Dom.get( "photo-flip-v" ).addEventListener( "click" , () => this.flip( "y" ) );
    Dom.get( "photo-adjust-reset" ).addEventListener( "click" , () => this.reset() );
    Dom.get( "photo-resize" ).addEventListener( "change" , () => this.paintResult() );
    Dom.get( "photo-adjust-cancel" ).addEventListener( "click" , () => this.close() );
    Dom.onPress( Dom.get( "photo-adjust-save" ) , () => this.save() );
  },

  open( photo , version , onSave ) {
    this.close();
    this.version = version;
    this.onSave = onSave;
    this.rotation = 0;
    this.flipX = 1;
    this.flipY = 1;
    Dom.show( Dom.get( "photo-view" ) , false );
    // The editor takes the whole width; the AI card steps aside (style.css).
    Dom.get( "photo-body" ).classList.add( "adjusting" );
    Dom.show( Dom.get( "photo-tools" ) , false );
    Dom.show( Dom.get( "photo-adjust" ) , true );
    Dom.show( Dom.get( "photo-adjust-progress" ) , false );
    this.markAspect( Dom.get( "photo-adjust" ).querySelector( "[data-aspect='free']" ) );
    // A fresh <img> each time: Cropper wraps the one it is given.
    const image = Dom.el( "img" , { class: "photo-adjust-img" , attrs: { alt: photo.title } } );
    Dom.swap( Dom.get( "photo-adjust-stage" ) , image );
    image.addEventListener( "load" , () => {
      this.cropper = new Cropper( image , {
        viewMode: 1,
        autoCropArea: 1,
        // The browser already turns the image upright; Cropper doing it too
        // would turn it twice.
        checkOrientation: false,
        zoomable: false,
        movable: false,
        background: true,
        responsive: true,
        crop: () => this.paintResult(),
      } );
    } , { once: true } );
    image.src = Api.versionImagePath( photo.id , version.id , "full" );
    Dom.reveal( Dom.get( "photo-adjust" ) , "start" );
  },

  close() {
    if ( this.cropper ) this.cropper.destroy();
    this.cropper = null;
    const body = Dom.get( "photo-body" );
    if ( body ) body.classList.remove( "adjusting" );
    const tools = Dom.get( "photo-tools" );
    if ( tools ) Dom.show( tools , true );
    const editor = Dom.get( "photo-adjust" );
    if ( !editor || editor.hidden ) return;
    Dom.show( editor , false );
    Dom.show( Dom.get( "photo-view" ) , true );
    Dom.clear( Dom.get( "photo-adjust-stage" ) );
  },

  aspect( button ) {
    if ( !this.cropper ) return;
    const kind = button.getAttribute( "data-aspect" );
    const ratio = kind === "free" ? NaN : kind === "original" ? this.version.width / this.version.height : Number( kind );
    this.cropper.setAspectRatio( ratio );
    this.markAspect( button );
  },

  markAspect( button ) {
    Dom.all( "[data-aspect]" , Dom.get( "photo-adjust" ) ).forEach( ( each ) => {
      each.classList.toggle( "active" , each === button );
      each.setAttribute( "aria-pressed" , String( each === button ) );
    } );
  },

  rotate( degrees ) {
    if ( !this.cropper ) return;
    this.rotation = ( this.rotation + degrees + 360 ) % 360;
    this.cropper.rotateTo( this.rotation );
  },

  flip( axis ) {
    if ( !this.cropper ) return;
    if ( axis === "x" ) {
      this.flipX = -this.flipX;
      this.cropper.scaleX( this.flipX );
    } else {
      this.flipY = -this.flipY;
      this.cropper.scaleY( this.flipY );
    }
  },

  reset() {
    if ( !this.cropper ) return;
    this.cropper.reset();
    this.rotation = 0;
    this.flipX = 1;
    this.flipY = 1;
    this.cropper.setAspectRatio( NaN );
    this.markAspect( Dom.get( "photo-adjust" ).querySelector( "[data-aspect='free']" ) );
    Dom.get( "photo-resize" ).value = "";
    this.paintResult();
  },

  // The crop's size, in the image's own pixels.
  cropSize() {
    const data = this.cropper.getData( true );
    return { width: data.width , height: data.height };
  },

  // The Resize choices fit the crop, and the line under them says what the
  // new version will measure.
  paintResult() {
    if ( !this.cropper ) return;
    const size = this.cropSize();
    const longest = Math.max( size.width , size.height );
    const select = Dom.get( "photo-resize" );
    const chosen = select.value;
    const options = [ Dom.el( "option" , { text: I18n.get( "photo.resize_keep" ) , attrs: { value: "" } } ) ];
    this.edges.filter( ( edge ) => edge < longest ).forEach( ( edge ) => {
      options.push( Dom.el( "option" , { text: I18n.get( "photo.resize_edge" ).replace( "{pixels}" , edge ) , attrs: { value: String( edge ) } } ) );
    } );
    const key = options.map( ( option ) => option.value ).join( "," );
    if ( select.dataset.key !== key ) {
      Dom.swap( select , ...options );
      select.dataset.key = key;
      select.value = options.some( ( option ) => option.value === chosen ) ? chosen : "";
    }
    const edge = Number( select.value ) || 0;
    const scale = edge ? edge / longest : 1;
    Dom.text( Dom.get( "photo-adjust-result" ) , I18n.get( "photo.result" )
      .replace( "{width}" , Math.round( size.width * scale ) )
      .replace( "{height}" , Math.round( size.height * scale ) ) );
  },

  // What was done, for the server to keep. Only what changed is in it.
  described( edge ) {
    const data = this.cropper.getData( true );
    const image = this.cropper.getImageData();
    const adjust = {};
    const whole = data.x <= 0 && data.y <= 0 && data.width >= Math.round( image.naturalWidth ) && data.height >= Math.round( image.naturalHeight );
    if ( !whole ) {
      Object.assign( adjust , { crop_x: Math.max( 0 , data.x ) , crop_y: Math.max( 0 , data.y ) , crop_width: data.width , crop_height: data.height } );
    }
    if ( this.rotation ) adjust.rotate = this.rotation;
    if ( this.flipX < 0 ) adjust.flip_horizontal = true;
    if ( this.flipY < 0 ) adjust.flip_vertical = true;
    if ( edge ) adjust.long_edge = edge;
    return adjust;
  },

  async save() {
    if ( !this.cropper ) return;
    const edge = Number( Dom.get( "photo-resize" ).value ) || 0;
    const adjust = this.described( edge );
    if ( Object.keys( adjust ).length === 0 ) {
      Dom.toast( I18n.get( "photo.nothing_changed" ) , "error" );
      return;
    }
    // A PNG or GIF stays lossless; anything else is a good JPEG.
    const png = this.version.type === "image/png" || this.version.type === "image/gif";
    const options = { imageSmoothingEnabled: true , imageSmoothingQuality: "high" };
    if ( !png ) options.fillColor = "#fff";
    if ( edge ) Object.assign( options , { maxWidth: edge , maxHeight: edge } );
    const canvas = this.cropper.getCroppedCanvas( options );
    if ( !canvas ) {
      App.showError( I18n.get( "photos.encode_failed" ) );
      return;
    }
    const blob = await PhotoImages.toBlob( canvas , png ? "image/png" : "image/jpeg" , 0.92 );
    const progress = ( sent , total ) => {
      Dom.text( Dom.get( "photo-adjust-progress" ) , I18n.get( "photo.saving" ).replace( "{percent}" , String( total ? Math.floor( sent * 100 / total ) : 100 ) ) );
      Dom.show( Dom.get( "photo-adjust-progress" ) , true );
    };
    progress( 0 , blob.size );
    try {
      await this.onSave( { blob: blob , canvas: canvas , adjust: adjust , extension: png ? ".png" : ".jpg" , progress: progress } );
    } catch ( error ) {
      Dom.show( Dom.get( "photo-adjust-progress" ) , false );
      App.showError( error.message );
      return;
    }
    this.close();
  },
};
