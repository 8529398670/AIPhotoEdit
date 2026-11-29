// The Photos screen: add photos, and every photo of yours as a tile that opens
// it (photo.js). The app opens here.
//
// Photos need file uploads (their images are files), so the screen stays
// hidden while files.enabled is off.
const Photos = {
  me: null,
  uploading: false,
  cancelled: false,
  // The search as last sent, and the offset of the next page.
  query: "",
  next: null,

  async init( me ) {
    this.me = me;
    if ( me.files_enabled === false ) return;
    Dom.show( Dom.get( "photos-panel" ) , true );
    Dom.get( "photos-input" ).addEventListener( "change" , ( event ) => this.addAll( Array.from( event.target.files ) ) );
    Dom.get( "photos-cancel" ).addEventListener( "click" , () => { this.cancelled = true; } );
    Dom.onPress( Dom.get( "photos-more" ) , () => this.load( this.next ) );
    Dom.typed( Dom.get( "photos-search" ) , () => this.refresh() );
    this.watchDrops( Dom.get( "photos-panel" ) );
    window.addEventListener( "beforeunload" , ( event ) => {
      if ( this.uploading ) event.preventDefault();
    } );
    Fresh.holdWhile( () => this.uploading );
    // Coming back from a photo shows what changed there.
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen === "photos" && this.loaded ) this.refresh();
    } );
    await this.refresh();
    this.loaded = true;
  },

  // The whole screen takes a drop, as on Files.
  watchDrops( panel ) {
    const carriesFiles = ( event ) => Array.from( event.dataTransfer.types ).includes( "Files" );
    const mark = ( on ) => panel.classList.toggle( "file-drop-active" , on );
    [ "dragenter" , "dragover" ].forEach( ( name ) => panel.addEventListener( name , ( event ) => {
      if ( !carriesFiles( event ) ) return;
      event.preventDefault();
      mark( true );
    } ) );
    panel.addEventListener( "dragleave" , ( event ) => {
      if ( !panel.contains( event.relatedTarget ) ) mark( false );
    } );
    panel.addEventListener( "drop" , ( event ) => {
      if ( !carriesFiles( event ) ) return;
      event.preventDefault();
      mark( false );
      if ( this.uploading ) Dom.toast( I18n.get( "files.drop_busy" ) , "error" );
      else this.addAll( Array.from( event.dataTransfer.files ) );
    } );
  },

  showProgress( name , sent , total ) {
    const bar = Dom.get( "photos-progress" );
    bar.max = Math.max( total , 1 );
    bar.value = sent;
    Dom.text( Dom.get( "photos-progress-text" ) , I18n.get( "photos.uploading" )
      .replace( "{name}" , name )
      .replace( "{percent}" , String( total ? Math.floor( sent * 100 / total ) : 100 ) ) );
    Dom.show( Dom.get( "photos-progress-box" ) , true );
  },

  // One after another; one that fails does not stop the rest. Adding one photo
  // opens it, since editing it is what comes next. Undo deletes what was added.
  async addAll( picked ) {
    const input = Dom.get( "photos-input" );
    const images = picked.filter( ( file ) => !file.type || file.type.startsWith( "image/" ) );
    if ( images.length === 0 ) {
      input.value = "";
      if ( picked.length > 0 ) App.showError( I18n.get( "photos.unsupported" ) );
      return;
    }
    input.disabled = true;
    this.uploading = true;
    this.cancelled = false;
    const added = [];
    const failed = [];
    let reason = "";
    for ( const file of images ) {
      if ( this.cancelled ) break;
      try {
        added.push( await this.add( file ) );
      } catch ( error ) {
        if ( this.cancelled ) break;
        failed.push( file.name );
        reason = error.message;
      }
    }
    this.uploading = false;
    input.value = "";
    input.disabled = false;
    Dom.show( Dom.get( "photos-progress-box" ) , false );
    if ( failed.length > 0 ) {
      App.showError( I18n.get( "photos.failed_list" ).replace( "{names}" , failed.join( ", " ) ).replace( "{reason}" , I18n.get( "errors." + reason ) || reason ) );
    }
    if ( added.length === 0 ) return;
    Undo.record( {
      label: I18n.get( added.length === 1 ? "undo.photo_added" : "undo.photos_added" ),
      undo: async () => { for ( const photo of added ) await Api.deletePhoto( photo.id ); await this.refresh(); },
      redo: async () => { for ( const photo of added ) await Api.restorePhoto( photo.id ); await this.refresh(); },
    } );
    if ( added.length === 1 && failed.length === 0 ) {
      Nav.go( "/photos/" + added[ 0 ].id );
      return;
    }
    Dom.toast( I18n.get( "photos.added" ).replace( "{count}" , added.length ) , "ok" );
    await this.refresh();
  },

  async add( file ) {
    this.showProgress( file.name , 0 , file.size );
    const image = await PhotoImages.prepare( file , file.name , ( sent , total ) => this.showProgress( file.name , sent , total ) , () => this.cancelled );
    try {
      return await Api.createPhoto( Object.assign( { title: PhotoImages.titleOf( file.name ) } , image ) );
    } catch ( error ) {
      await Api.deleteFile( image.file_id ).catch( () => {} );
      await Api.deleteFile( image.thumb_id ).catch( () => {} );
      throw error;
    }
  },

  tile( photo ) {
    const count = I18n.get( photo.versions === 1 ? "photos.one_version" : "photos.versions" ).replace( "{count}" , photo.versions );
    const image = Dom.el( "img" , {
      class: "card-img-top photo-tile-img",
      attrs: { src: Api.versionImagePath( photo.id , photo.current , "thumb" ) , alt: photo.title , loading: "lazy" , decoding: "async" },
    } );
    return Dom.el( "div" , { class: "col" , children: [
      Dom.el( "a" , {
        class: "card h-100 photo-tile text-reset text-decoration-none",
        attrs: { href: "/photos/" + photo.id },
        children: [
          image,
          Dom.el( "div" , { class: "card-body p-2" , children: [
            Dom.el( "div" , { class: "small fw-semibold text-truncate" , text: photo.title } ),
            Dom.el( "div" , { class: "small text-body-secondary text-truncate" , children: [
              document.createTextNode( count + " · " ),
              Dom.when( photo.updated_at ),
            ] } ),
          ] } ),
        ],
      } ),
    ] } );
  },

  async refresh() {
    this.query = Dom.get( "photos-search" ).value.trim();
    await this.load( 0 );
  },

  // The first page replaces the grid in one step; a later one is added to it.
  async load( offset ) {
    let page;
    try {
      page = await Api.photos( offset , { q: this.query } );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    const grid = Dom.get( "photos-grid" );
    const tiles = page.photos.map( ( photo ) => this.tile( photo ) );
    if ( offset ) tiles.forEach( ( tile ) => grid.appendChild( tile ) );
    else Dom.swap( grid , ...tiles );
    this.next = page.next;
    Dom.show( Dom.get( "photos-more" ) , page.next !== null && page.next !== undefined );
    Dom.show( Dom.get( "photos-empty" ) , page.total === 0 && this.query === "" );
    Dom.show( Dom.get( "photos-no-match" ) , page.total === 0 && this.query !== "" );
  },
};
