// "Add a person" in the Edit with AI card: who (any version of any of your
// photos) and where (a box dragged on the photo), then one of two ways:
//
// - Let AI add them: an AI edit with mode "insert". The server sends the
//   photo, the person and a copy of the photo with the box outlined in red
//   (app/models/compose.py), so the model knows exactly where they go.
// - Place them myself: the person is cut out once (an edit with mode
//   "cutout" on their own photo, kept as a version of it), dragged and sized
//   over the photo here, and saved as a "place" version made in the browser.
//   The face is then exactly theirs; "Blend in" is an optional AI pass that
//   only matches light, colour and shadow inside the box.
//
// The service and model are the card's own pickers (photo_edit.js). Photo
// (photo.js) calls shown() whenever the version being looked at changes.
const PhotoInsert = {
  POLL_MS: 1500,
  // Smallest box worth keeping, as a fraction of the photo's side.
  minBox: 0.02,
  on: false,
  photo: null,
  version: null,
  // { photoId , versionId , title , label , version }
  person: null,
  // { x , y , w , h } as fractions of the photo, or null.
  box: null,
  // While placing: the cutout's rect (fractions), its natural aspect, flip.
  placing: null,
  // Photo titles by id, for naming versions made from another photo.
  titles: {},
  prompts: null,

  init( me ) {
    if ( me.files_enabled === false ) return;
    Dom.onPress( Dom.get( "photo-mode-edit" ) , () => this.setMode( false ) );
    Dom.onPress( Dom.get( "photo-mode-insert" ) , () => this.setMode( true ) );
    Dom.onPress( Dom.get( "photo-insert-choose" ) , () => this.openPicker() );
    Dom.onPress( Dom.get( "photo-insert-clear" ) , () => this.setBox( null ) );
    Dom.onPress( Dom.get( "photo-insert-ai" ) , () => this.runAi() );
    Dom.onPress( Dom.get( "photo-insert-place" ) , () => this.placeMyself() );
    Dom.onPress( Dom.get( "photo-blend" ) , () => this.blend() );
    Dom.onPress( Dom.get( "insert-back" ) , () => this.listPhotos() );
    Dom.onPress( Dom.get( "insert-tab-people" ) , () => this.listPeople() );
    Dom.onPress( Dom.get( "insert-tab-photos" ) , () => this.listPhotos() );
    Dom.onPress( Dom.get( "photo-place-flip" ) , () => this.flip() );
    Dom.onPress( Dom.get( "photo-place-save" ) , () => this.savePlaced() );
    Dom.onPress( Dom.get( "photo-place-cancel" ) , () => this.closePlacer() );
    Dom.get( "insert-upload" ).addEventListener( "change" , ( event ) => this.upload( event.target ) );
    this.wireMarking();
    this.wirePlacing();
    window.addEventListener( "resize" , () => this.paintOverlay() );
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen !== "photo" ) this.closePlacer();
    } );
    this.loadTitles();
  },

  async loadTitles() {
    try {
      const reply = await Api.photos( 0 , { limit: 200 } );
      reply.photos.forEach( ( photo ) => { this.titles[ photo.id ] = photo.title; } );
    } catch ( error ) {
      return;
    }
    if ( Photo.photo ) Photo.show( Photo.photo , Photo.selected );
  },

  titleOf( photoId ) {
    return this.titles[ photoId ] || I18n.get( "insert.someone" );
  },

  shown( photo , version ) {
    if ( this.photo && this.photo.id !== photo.id ) {
      this.closePlacer();
      this.setBox( null );
    }
    this.photo = photo;
    this.version = version;
    this.titles[ photo.id ] = photo.title;
    Dom.show( Dom.get( "photo-blend" ) , version.op === "place" && Boolean( version.place ) );
    this.paintOverlay();
  },

  // -- the two modes of the card -------------------------------------------

  setMode( insert ) {
    if ( this.placing ) return;
    this.on = insert;
    const label = Dom.get( "photo-ai-prompt-row" ).querySelector( "label" );
    const prompt = Dom.get( "photo-ai-prompt" );
    if ( !this.prompts ) this.prompts = { label: label.textContent , placeholder: prompt.placeholder };
    Dom.text( label , insert ? I18n.get( "insert.prompt_label" ) : this.prompts.label );
    prompt.placeholder = insert ? I18n.get( "insert.prompt_placeholder" ) : this.prompts.placeholder;
    [ [ "photo-mode-edit" , !insert ] , [ "photo-mode-insert" , insert ] ].forEach( ( [ id , pressed ] ) => {
      Dom.get( id ).classList.toggle( "active" , pressed );
      Dom.get( id ).setAttribute( "aria-pressed" , String( pressed ) );
    } );
    Dom.show( Dom.get( "photo-insert" ) , insert );
    Dom.show( Dom.get( "photo-ai-presets-row" ) , !insert );
    Dom.show( Dom.get( "photo-ai-save-preset" ) , !insert );
    Dom.show( Dom.get( "photo-ai-run" ) , !insert );
    Dom.show( Dom.get( "photo-insert-ai" ) , insert );
    Dom.show( Dom.get( "photo-insert-place" ) , insert );
    Dom.clearFieldError( prompt );
    this.paintOverlay();
  },

  // -- who -------------------------------------------------------------------

  modal() {
    return bootstrap.Modal.getOrCreateInstance( Dom.get( "insert-modal" ) );
  },

  openPicker() {
    this.modal().show();
    this.listPeople();
  },

  tab( people ) {
    Dom.get( "insert-tab-people" ).classList.toggle( "active" , people );
    Dom.get( "insert-tab-photos" ).classList.toggle( "active" , !people );
  },

  // People first: picking someone by name sends their best faces and
  // description along, which keeps the face truer than one photo alone.
  async listPeople() {
    this.tab( true );
    Dom.text( Dom.get( "insert-modal-title" ) , I18n.get( "insert.pick_person" ) );
    Dom.show( Dom.get( "insert-back" ) , false );
    this.status( I18n.get( "insert.loading" ) );
    let reply;
    try {
      reply = await Api.request( "/api/people" );
    } catch ( error ) {
      this.status( error.message );
      return;
    }
    this.status( "" );
    const chosen = reply.people.filter( ( person ) => person.body_shot && ( person.name || person.faces >= 2 ) );
    const grid = Dom.get( "insert-grid" );
    if ( !chosen.length ) {
      Dom.swap( grid , Dom.el( "p" , { class: "col-12 small text-body-secondary" , text: I18n.get( "insert.no_people" ) } ) );
      return;
    }
    Dom.swap( grid , ...chosen.map( ( person ) => this.tile(
      People.cropPath( person.cover ),
      person.name || I18n.get( "people.unnamed" ),
      I18n.get( "people.faces" ).replace( "{count}" , person.faces ).replace( "{photos}" , person.photos ),
      () => this.choosePerson( person ),
    ) ) );
  },

  async choosePerson( person ) {
    let photo;
    try {
      photo = await Api.photo( person.body_shot.photo_id );
    } catch ( error ) {
      this.status( error.message );
      return;
    }
    const version = photo.versions.find( ( each ) => each.id === person.body_shot.version_id ) || photo.versions[ 0 ];
    this.titles[ photo.id ] = photo.title;
    const name = person.name || I18n.get( "people.unnamed" );
    this.person = {
      photoId: photo.id,
      versionId: version.id,
      title: name,
      label: photo.title,
      version: version,
      personId: person.id,
      cover: person.cover,
    };
    this.modal().hide();
    this.paintPerson();
  },

  status( text ) {
    Dom.text( Dom.get( "insert-status" ) , text || "" );
  },

  tile( image , title , detail , onPick ) {
    return Dom.el( "div" , { class: "col" , children: [
      Dom.el( "button" , {
        class: "insert-tile btn btn-outline-secondary w-100 h-100 p-1 d-flex flex-column align-items-stretch text-start",
        attrs: { type: "button" },
        on: { click: onPick },
        children: [
          Dom.el( "img" , { class: "insert-tile-img rounded" , attrs: { src: image , alt: "" , loading: "lazy" } } ),
          Dom.el( "span" , { class: "small fw-semibold text-truncate mt-1" , text: title } ),
          detail ? Dom.el( "span" , { class: "small text-body-secondary text-truncate" , text: detail } ) : null,
        ].filter( Boolean ),
      } ),
    ] } );
  },

  async listPhotos() {
    this.tab( false );
    Dom.text( Dom.get( "insert-modal-title" ) , I18n.get( "insert.pick_photo" ) );
    Dom.show( Dom.get( "insert-back" ) , false );
    this.status( I18n.get( "insert.loading" ) );
    let reply;
    try {
      reply = await Api.photos( 0 , { limit: 200 } );
    } catch ( error ) {
      this.status( error.message );
      return;
    }
    this.status( "" );
    reply.photos.forEach( ( photo ) => { this.titles[ photo.id ] = photo.title; } );
    const grid = Dom.get( "insert-grid" );
    if ( !reply.photos.length ) {
      Dom.swap( grid , Dom.el( "p" , { class: "col-12 small text-body-secondary" , text: I18n.get( "insert.no_photos" ) } ) );
      return;
    }
    Dom.swap( grid , ...reply.photos.map( ( photo ) => this.tile(
      Api.versionImagePath( photo.id , photo.current , "thumb" ),
      photo.title,
      this.photo && photo.id === this.photo.id ? I18n.get( "insert.same_photo" ) : "",
      () => this.listVersions( photo.id ),
    ) ) );
  },

  async listVersions( photoId ) {
    this.status( I18n.get( "insert.loading" ) );
    let photo;
    try {
      photo = await Api.photo( photoId );
    } catch ( error ) {
      this.status( error.message );
      return;
    }
    this.status( "" );
    if ( photo.versions.length === 1 ) {
      this.choose( photo , photo.versions[ 0 ] );
      return;
    }
    Dom.text( Dom.get( "insert-modal-title" ) , I18n.get( "insert.pick_version" ).replace( "{title}" , photo.title ) );
    Dom.show( Dom.get( "insert-back" ) , true );
    // Newest first: a cutout made last time is usually the one wanted.
    const numbered = photo.versions.map( ( version , index ) => ( { version , index } ) ).reverse();
    Dom.swap( Dom.get( "insert-grid" ) , ...numbered.map( ( { version , index } ) => this.tile(
      Api.versionImagePath( photo.id , version.id , "thumb" ),
      this.versionLabel( version , index ),
      Dom.ago( new Date( version.created_at ) ),
      () => this.choose( photo , version ),
    ) ) );
  },

  versionLabel( version , index ) {
    return ( index > 0 ? "#" + index + " " : "" ) + Photo.describe( version );
  },

  choose( photo , version ) {
    const index = photo.versions.findIndex( ( each ) => each.id === version.id );
    this.person = {
      photoId: photo.id,
      versionId: version.id,
      title: photo.title,
      label: this.versionLabel( version , index ),
      version: version,
    };
    this.titles[ photo.id ] = photo.title;
    this.modal().hide();
    this.paintPerson();
  },

  paintPerson() {
    const person = this.person;
    const thumb = Dom.get( "photo-insert-thumb" );
    if ( person ) thumb.src = person.cover ? People.cropPath( person.cover ) : Api.versionImagePath( person.photoId , person.versionId , "thumb" );
    Dom.show( thumb , Boolean( person ) );
    let words = I18n.get( "insert.nobody" );
    if ( person && person.personId ) words = I18n.get( "insert.who_person" ).replace( "{name}" , person.title );
    else if ( person ) words = I18n.get( "insert.who" ).replace( "{title}" , person.title ).replace( "{label}" , person.label );
    Dom.text( Dom.get( "photo-insert-who" ) , words );
  },

  async upload( input ) {
    const file = input.files && input.files[ 0 ];
    input.value = "";
    if ( !file ) return;
    const progress = ( sent , total ) => this.status( I18n.get( "insert.uploading" )
      .replace( "{percent}" , String( total ? Math.floor( sent * 100 / total ) : 100 ) ) );
    try {
      progress( 0 , file.size );
      const image = await PhotoImages.prepare( file , file.name , progress );
      const photo = await Api.createPhoto( Object.assign( { title: PhotoImages.titleOf( file.name ) } , image ) );
      this.status( "" );
      this.choose( photo , photo.versions[ 0 ] );
    } catch ( error ) {
      this.status( error.message );
    }
  },

  // -- where -----------------------------------------------------------------

  // The overlay takes pointer input only while marking or placing, so the
  // photo is otherwise as it always was.
  paintOverlay() {
    const mark = Dom.get( "photo-mark" );
    Dom.show( mark , this.on || Boolean( this.placing ) );
    mark.classList.toggle( "marking" , this.on && !this.placing );
    const boxEl = Dom.get( "photo-mark-box" );
    const box = this.box;
    Dom.show( boxEl , Boolean( box ) && !this.placing );
    if ( box ) this.position( boxEl , box );
    Dom.show( Dom.get( "photo-insert-clear" ) , Boolean( box ) );
    Dom.text( Dom.get( "photo-insert-where" ) , I18n.get( box ? "insert.where_set" : "insert.where_hint" ) );
    if ( this.placing ) this.paintPlaced();
  },

  position( element , rect ) {
    element.style.left = ( rect.x * 100 ) + "%";
    element.style.top = ( rect.y * 100 ) + "%";
    element.style.width = ( rect.w * 100 ) + "%";
    element.style.height = ( rect.h * 100 ) + "%";
  },

  setBox( box ) {
    this.box = box;
    this.paintOverlay();
  },

  // Where a pointer is on the photo, as fractions, kept inside it.
  spot( event ) {
    const rect = Dom.get( "photo-mark" ).getBoundingClientRect();
    const clamp = ( value ) => Math.min( 1 , Math.max( 0 , value ) );
    return { x: clamp( ( event.clientX - rect.left ) / rect.width ) , y: clamp( ( event.clientY - rect.top ) / rect.height ) };
  },

  wireMarking() {
    const mark = Dom.get( "photo-mark" );
    let start = null;
    const rect = ( a , b ) => ( {
      x: Math.min( a.x , b.x ), y: Math.min( a.y , b.y ),
      w: Math.abs( a.x - b.x ), h: Math.abs( a.y - b.y ),
    } );
    mark.addEventListener( "pointerdown" , ( event ) => {
      if ( !this.on || this.placing || event.button !== 0 ) return;
      event.preventDefault();
      start = this.spot( event );
      mark.setPointerCapture( event.pointerId );
    } );
    mark.addEventListener( "pointermove" , ( event ) => {
      if ( !start ) return;
      this.box = rect( start , this.spot( event ) );
      this.paintOverlay();
    } );
    const end = ( event ) => {
      if ( !start ) return;
      const box = rect( start , this.spot( event ) );
      start = null;
      this.setBox( box.w >= this.minBox && box.h >= this.minBox ? box : null );
    };
    mark.addEventListener( "pointerup" , end );
    mark.addEventListener( "pointercancel" , () => { start = null; this.paintOverlay(); } );
  },

  // -- way 1: let AI add them ------------------------------------------------

  ready() {
    if ( PhotoEdit.busy() || !this.version ) return false;
    if ( !this.person ) {
      Dom.toast( I18n.get( "insert.need_person" ) , "error" );
      return false;
    }
    if ( !this.box ) {
      Dom.toast( I18n.get( "insert.need_box" ) , "error" );
      return false;
    }
    return true;
  },

  words() {
    return Dom.get( "photo-ai-prompt" ).value.trim();
  },

  count() {
    return Number( Dom.get( "photo-ai-count" ).value ) || 1;
  },

  async runAi() {
    if ( !this.ready() ) return;
    const service = PhotoEdit.service();
    const model = PhotoEdit.model();
    if ( !service || !model ) return;
    if ( model.max_images < 2 ) {
      Dom.toast( I18n.get( "insert.need_images" ).replace( "{model}" , model.label ) , "error" );
      return;
    }
    await PhotoEdit.start( {
      version_id: this.version.id,
      provider: service.id,
      model: model.id,
      prompt: this.words(),
      count: this.count(),
      mode: "insert",
      inputs: [ { photo_id: this.person.photoId , version_id: this.person.versionId } ],
      box: this.box,
      person_id: this.person.personId || "",
    } );
    // The result keeps the box (More like this reuses it); the outline would
    // only hide the person just added.
    if ( PhotoEdit.busy() ) this.setBox( null );
  },

  // -- way 2: place them by hand ---------------------------------------------

  isCutout( version ) {
    return version.op === "ai" && Boolean( version.ai ) && ( version.ai.mode === "cutout" || version.ai.model === "remove-background" );
  },

  async placeMyself() {
    if ( !this.ready() ) return;
    let cutout = this.person;
    if ( !this.isCutout( cutout.version ) ) {
      cutout = await this.cutOut( cutout );
      if ( !cutout ) return;
    }
    this.openPlacer( cutout );
  },

  // Cuts the person out as a new version of their own photo, and answers
  // the person as that version (or null). The service chosen in the edit
  // panel goes first, then the rest best first; any that fails (a stuck
  // key, no balance, a refusal) hands over to the next, and if all fail
  // each one's reason is shown, so a bad key is plain to see.
  async cutOut( person ) {
    const chosen = Dom.get( "photo-ai-provider" ).value;
    const choices = ( ( PhotoEdit.status && PhotoEdit.status.cutouts ) || [] ).slice()
      .sort( ( a , b ) => ( b.provider === chosen ) - ( a.provider === chosen ) );
    if ( !choices.length ) {
      Dom.toast( I18n.get( "insert.no_cutout" ) , "error" );
      return null;
    }
    const reasons = [];
    for ( const choice of choices ) {
      const outcome = await this.cutWith( person , choice );
      if ( typeof outcome !== "string" ) return outcome;
      reasons.push( ( choice.service_label || choice.provider ) + ": " + outcome );
    }
    App.showError( I18n.get( "insert.cut_failed" ).replace( "{error}" , reasons.join( "; " ) ) );
    return null;
  },

  // The cut-out person, null if the version vanished, or why it failed.
  async cutWith( person , choice ) {
    const line = Dom.get( "photo-insert-where" );
    const began = Date.now();
    const say = () => Dom.text( line , I18n.get( "insert.cutting" )
      .replace( "{service}" , choice.service_label || choice.provider )
      .replace( "{seconds}" , String( Math.round( ( Date.now() - began ) / 1000 ) ) ) );
    say();
    let job;
    try {
      job = await Api.startEdit( person.photoId , {
        version_id: person.versionId, provider: choice.provider, model: choice.model, mode: "cutout", count: 1,
      } );
      while ( job.state === "queued" || job.state === "running" ) {
        await new Promise( ( resolve ) => setTimeout( resolve , this.POLL_MS ) );
        say();
        job = await Api.edit( job.id );
      }
    } catch ( error ) {
      this.paintOverlay();
      return error.message || String( error );
    }
    this.paintOverlay();
    if ( !job.made.length ) return job.error || job.state;
    PhotoEdit.refreshAllowance();
    const photo = await Api.photo( person.photoId );
    const version = photo.versions.find( ( each ) => each.id === job.made[ 0 ] );
    if ( !version ) return null;
    this.choose( photo , version );
    // Still the same person from People, now cut out.
    if ( person.personId ) Object.assign( this.person , { personId: person.personId , cover: person.cover , title: person.title } );
    this.paintPerson();
    return this.person;
  },

  openPlacer( cutout ) {
    const img = Dom.get( "photo-place-img" );
    img.onload = () => {
      const aspect = img.naturalWidth / img.naturalHeight;
      const frame = Dom.get( "photo-mark" ).getBoundingClientRect();
      const box = this.box;
      // As tall as the box, centred in it; narrower if it would spill out.
      let h = box.h;
      let w = h * frame.height * aspect / frame.width;
      if ( w > box.w ) {
        w = box.w;
        h = w * frame.width / aspect / frame.height;
      }
      this.placing = {
        cutout: cutout, aspect: aspect, flip: false,
        rect: { x: box.x + ( box.w - w ) / 2 , y: box.y + box.h - h , w: w , h: h },
      };
      Dom.show( img , true );
      Dom.show( Dom.get( "photo-place-handle" ) , true );
      Dom.show( Dom.get( "photo-place-tools" ) , true );
      Dom.get( "photo-ai" ).classList.add( "ai-busy" );
      this.paintOverlay();
    };
    img.src = Api.versionImagePath( cutout.photoId , cutout.versionId , "full" );
  },

  paintPlaced() {
    const placing = this.placing;
    const img = Dom.get( "photo-place-img" );
    this.position( img , placing.rect );
    img.classList.toggle( "flipped" , placing.flip );
    const handle = Dom.get( "photo-place-handle" );
    handle.style.left = ( ( placing.rect.x + placing.rect.w ) * 100 ) + "%";
    handle.style.top = ( ( placing.rect.y + placing.rect.h ) * 100 ) + "%";
  },

  flip() {
    if ( !this.placing ) return;
    this.placing.flip = !this.placing.flip;
    this.paintPlaced();
  },

  wirePlacing() {
    let drag = null;
    const begin = ( event , kind ) => {
      if ( !this.placing || event.button !== 0 ) return;
      event.preventDefault();
      event.stopPropagation();
      drag = { kind: kind , from: this.spot( event ) , rect: Object.assign( {} , this.placing.rect ) };
      event.target.setPointerCapture( event.pointerId );
    };
    const move = ( event ) => {
      if ( !drag || !this.placing ) return;
      const at = this.spot( event );
      const rect = Object.assign( {} , drag.rect );
      if ( drag.kind === "move" ) {
        rect.x = Math.min( 1 - rect.w , Math.max( 0 , rect.x + at.x - drag.from.x ) );
        rect.y = Math.min( 1 - rect.h , Math.max( 0 , rect.y + at.y - drag.from.y ) );
      } else {
        // The corner follows the pointer; the shape stays the cutout's.
        const frame = Dom.get( "photo-mark" ).getBoundingClientRect();
        const ratio = this.placing.aspect * frame.height / frame.width;
        const w = Math.max( this.minBox , Math.min( 1 - rect.x , at.x - rect.x , ( 1 - rect.y ) * ratio ) );
        rect.w = w;
        rect.h = w / ratio;
      }
      this.placing.rect = rect;
      this.paintPlaced();
    };
    const end = () => { drag = null; };
    const img = Dom.get( "photo-place-img" );
    const handle = Dom.get( "photo-place-handle" );
    img.addEventListener( "pointerdown" , ( event ) => begin( event , "move" ) );
    handle.addEventListener( "pointerdown" , ( event ) => begin( event , "size" ) );
    [ img , handle ].forEach( ( element ) => {
      element.addEventListener( "pointermove" , move );
      element.addEventListener( "pointerup" , end );
      element.addEventListener( "pointercancel" , end );
    } );
  },

  closePlacer() {
    if ( !this.placing ) return;
    this.placing = null;
    Dom.show( Dom.get( "photo-place-img" ) , false );
    Dom.show( Dom.get( "photo-place-handle" ) , false );
    Dom.show( Dom.get( "photo-place-tools" ) , false );
    Dom.show( Dom.get( "photo-place-progress" ) , false );
    Dom.get( "photo-ai" ).classList.remove( "ai-busy" );
    this.paintOverlay();
  },

  async bitmapOf( path ) {
    const reply = await fetch( path , { credentials: "same-origin" } );
    if ( !reply.ok ) throw new Error( I18n.get( "photos.encode_failed" ) );
    return PhotoImages.decode( await reply.blob() );
  },

  // The cutout drawn at width x height, flipped if asked, with its edges
  // softened by soft pixels: its own alpha, blurred, masks it.
  cutoutCanvas( bitmap , width , height , flip , soft ) {
    const canvas = document.createElement( "canvas" );
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext( "2d" );
    context.imageSmoothingQuality = "high";
    if ( flip ) {
      context.translate( width , 0 );
      context.scale( -1 , 1 );
    }
    context.drawImage( bitmap , 0 , 0 , width , height );
    if ( soft > 0 ) {
      const mask = document.createElement( "canvas" );
      mask.width = width;
      mask.height = height;
      const masking = mask.getContext( "2d" );
      masking.filter = "blur(" + soft + "px)";
      masking.drawImage( canvas , 0 , 0 );
      context.setTransform( 1 , 0 , 0 , 1 , 0 , 0 );
      context.globalCompositeOperation = "destination-in";
      context.drawImage( mask , 0 , 0 );
    }
    return canvas;
  },

  async savePlaced() {
    const placing = this.placing;
    if ( !placing || !this.version ) return;
    const photo = this.photo;
    const parent = this.version;
    const progressLine = Dom.get( "photo-place-progress" );
    const progress = ( sent , total ) => {
      Dom.text( progressLine , I18n.get( "insert.saving" ).replace( "{percent}" , String( total ? Math.floor( sent * 100 / total ) : 100 ) ) );
      Dom.show( progressLine , true );
    };
    progress( 0 , 1 );
    let made;
    try {
      const [ base , person ] = await Promise.all( [
        this.bitmapOf( Api.versionImagePath( photo.id , parent.id , "full" ) ),
        this.bitmapOf( Api.versionImagePath( placing.cutout.photoId , placing.cutout.versionId , "full" ) ),
      ] );
      const canvas = document.createElement( "canvas" );
      canvas.width = base.width;
      canvas.height = base.height;
      const context = canvas.getContext( "2d" );
      context.drawImage( base , 0 , 0 );
      const rect = placing.rect;
      const width = Math.max( 1 , Math.round( rect.w * base.width ) );
      const height = Math.max( 1 , Math.round( rect.h * base.height ) );
      const soft = Number( Dom.get( "photo-place-soft" ).value ) * Math.max( 1 , base.width / 1000 );
      context.drawImage( this.cutoutCanvas( person , width , height , placing.flip , soft ) , Math.round( rect.x * base.width ) , Math.round( rect.y * base.height ) );
      const png = parent.type === "image/png";
      const blob = await PhotoImages.toBlob( canvas , png ? "image/png" : "image/jpeg" , 0.92 );
      const name = photo.title + "-" + ( photo.versions.length + 1 ) + ( png ? ".png" : ".jpg" );
      const image = await PhotoImages.prepare( blob , name , progress , null , canvas );
      try {
        made = await Api.addVersion( photo.id , Object.assign( {
          parent_id: parent.id,
          op: "place",
          place: { inputs: [ { photo_id: placing.cutout.photoId , version_id: placing.cutout.versionId } ] , box: rect },
        } , image ) );
      } catch ( error ) {
        await Api.deleteFile( image.file_id ).catch( () => {} );
        await Api.deleteFile( image.thumb_id ).catch( () => {} );
        throw error;
      }
    } catch ( error ) {
      Dom.show( progressLine , false );
      App.showError( error.message );
      return;
    }
    this.closePlacer();
    this.setBox( null );
    Photo.show( made , made.version_id );
    Undo.record( {
      label: I18n.get( "undo.version_added" ),
      screen: null,
      undo: async () => { const back = await Api.deleteVersion( photo.id , made.version_id ); Photo.showIf( back , parent.id ); },
      redo: async () => { const back = await Api.restoreVersion( photo.id , made.version_id ); Photo.showIf( back , made.version_id ); },
    } );
  },

  // -- blend in --------------------------------------------------------------

  async blend() {
    const version = this.version;
    if ( !version || version.op !== "place" || !version.place || PhotoEdit.busy() ) return;
    const service = PhotoEdit.service();
    const model = PhotoEdit.model();
    if ( !service || !model ) return;
    await PhotoEdit.start( {
      version_id: version.id,
      provider: service.id,
      model: model.id,
      prompt: this.on ? this.words() : "",
      count: this.count(),
      mode: "blend",
      inputs: [],
      box: version.place.box,
    } );
  },
};
