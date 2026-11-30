// "Add a person" in the Edit with AI card: who (any version of any of your
// photos, or someone from People) and where (a box dragged on the photo),
// then Add: an AI edit with mode "insert". The server sends the photo, the
// person and a copy of the photo with the box outlined in red
// (app/models/compose.py), so the model knows exactly where they go.
//
// "Blend in" is still offered on a "place" version (a person pasted in by
// hand, which older versions of this card could make): an AI pass that only
// matches light, colour and shadow inside the box.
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
    Dom.onPress( Dom.get( "photo-blend" ) , () => this.blend() );
    Dom.onPress( Dom.get( "insert-back" ) , () => this.listPhotos() );
    Dom.onPress( Dom.get( "insert-tab-people" ) , () => this.listPeople() );
    Dom.onPress( Dom.get( "insert-tab-photos" ) , () => this.listPhotos() );
    Dom.get( "insert-upload" ).addEventListener( "change" , ( event ) => this.upload( event.target ) );
    this.wireMarking();
    window.addEventListener( "resize" , () => this.paintOverlay() );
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
    if ( this.photo && this.photo.id !== photo.id ) this.setBox( null );
    this.photo = photo;
    this.version = version;
    this.titles[ photo.id ] = photo.title;
    Dom.show( Dom.get( "photo-blend" ) , version.op === "place" && Boolean( version.place ) );
    this.paintOverlay();
  },

  // -- the two modes of the card -------------------------------------------

  setMode( insert ) {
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
    // Newest first: usually the one wanted.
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

  // The overlay takes pointer input only while marking, so the photo is
  // otherwise as it always was.
  paintOverlay() {
    const mark = Dom.get( "photo-mark" );
    Dom.show( mark , this.on );
    mark.classList.toggle( "marking" , this.on );
    const boxEl = Dom.get( "photo-mark-box" );
    const box = this.box;
    Dom.show( boxEl , Boolean( box ) );
    if ( box ) this.position( boxEl , box );
    Dom.show( Dom.get( "photo-insert-clear" ) , Boolean( box ) );
    Dom.text( Dom.get( "photo-insert-where" ) , I18n.get( box ? "insert.where_set" : "insert.where_hint" ) );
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
      if ( !this.on || event.button !== 0 ) return;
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

  // -- add -------------------------------------------------------------------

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
