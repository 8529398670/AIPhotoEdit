// One photo's screen (/photos/<id>): the version being looked at, big, and the
// history beside it as a tree. Every edit adds a version under the one it was
// made from, so picking an older version and editing again starts a new branch
// and keeps the other. Nothing here overwrites anything.
//
// Nav gives the id (Nav.param); the screen loads whenever it is opened.
const Photo = {
  me: null,
  photo: null,
  // The version showing, by id.
  selected: "",
  // Bumped by each load, so an answer to an older one is dropped.
  turn: 0,

  init( me ) {
    this.me = me;
    if ( me.files_enabled === false ) return;
    Dom.show( Dom.get( "photo-panel" ) , true );
    Dom.onPress( Dom.get( "photo-adjust-button" ) , () => this.adjust() );
    Dom.onPress( Dom.get( "photo-delete-version" ) , () => this.deleteVersion() );
    Dom.onPress( Dom.get( "photo-delete" ) , () => this.deletePhoto() );
    Dom.onPress( Dom.get( "photo-more" ) , () => PhotoEdit.moreLikeThis( this.version( this.selected ) ) );
    // The tools live in the top bar on a wide screen, and between the photo
    // and Edit with AI on a narrow one (the same breakpoint as the columns).
    this.wide = window.matchMedia( "(min-width: 992px)" );
    this.wide.addEventListener( "change" , () => this.placeTools() );
    this.placeTools();
    PhotoAdjust.init();
    PhotoEdit.init( me );
    PhotoInsert.init( me );
    PhotoZoom.init();
    window.addEventListener( "nav" , ( event ) => {
      // The way back and the title sit in the top bar on this screen only.
      const onPhoto = event.detail.screen === "photo";
      Dom.show( Dom.get( "nav-photo" ) , onPhoto );
      // On a phone the photo's title needs the bar more than the app's name.
      Dom.get( "nav-brand" ).classList.toggle( "d-none" , onPhoto );
      Dom.get( "nav-brand" ).classList.toggle( "d-md-inline-block" , onPhoto );
      if ( event.detail.screen === "photo" ) this.open( Nav.param );
      else PhotoAdjust.close();
    } );
  },

  placeTools() {
    const tools = Dom.get( "photo-tools" );
    const home = this.wide.matches ? Dom.get( "nav-photo-tools" ) : Dom.get( "photo-tools-slot" );
    if ( tools.parentElement !== home ) home.appendChild( tools );
    // One line in the bar; free to wrap in the row under the photo.
    tools.classList.toggle( "flex-wrap" , !this.wide.matches );
    tools.classList.toggle( "flex-nowrap" , this.wide.matches );
  },

    async open( id ) {
    if ( this.photo && this.photo.id === id ) {
      // Back on the same photo: what is shown is still right, but refresh it.
      await this.load( id , this.selected );
      return;
    }
    PhotoAdjust.close();
    this.photo = null;
    Dom.show( Dom.get( "photo-body" ) , false );
    Dom.show( Dom.get( "photo-missing" ) , false );
    await this.load( id );
  },

  // Fetches the photo and shows it, on select if that is still a version.
  async load( id , select ) {
    const turn = ++this.turn;
    let photo;
    try {
      photo = await Api.photo( id );
    } catch ( error ) {
      if ( turn !== this.turn ) return;
      if ( error.status === 404 ) {
        Dom.text( Dom.get( "photo-title" ) , I18n.get( "photo.missing_heading" ) );
        Dom.show( Dom.get( "photo-body" ) , false );
        Dom.show( Dom.get( "photo-missing" ) , true );
        return;
      }
      App.showError( error.message );
      return;
    }
    if ( turn !== this.turn ) return;
    this.show( photo , select );
  },

  show( photo , select ) {
    this.photo = photo;
    const known = ( id ) => id && photo.versions.some( ( version ) => version.id === id );
    this.selected = known( select ) ? select : photo.current;
    this.paintTitle();
    Dom.swap( Dom.get( "photo-tree" ) , this.tree() );
    Dom.text( Dom.get( "photo-history-count" ) , String( photo.versions.length ) );
    this.paintSelected();
    Dom.show( Dom.get( "photo-missing" ) , false );
    Dom.show( Dom.get( "photo-body" ) , true );
    PeopleFaces.load( photo );
  },

  version( id ) {
    return this.photo.versions.find( ( version ) => version.id === id );
  },

  // The title edits in place, with undo.
  paintTitle() {
    const photo = this.photo;
    const title = Dom.editable( photo.title , {
      label: I18n.get( "photo.title_label" ),
      maxLength: 120,
      save: async ( value ) => {
        const previous = photo.title;
        const renamed = await Api.renamePhoto( photo.id , value );
        photo.title = renamed.title;
        document.title = renamed.title + " · " + I18n.get( "app.title" );
        Undo.record( {
          label: I18n.get( "undo.photo_renamed" ),
          screen: null,
          undo: async () => { await Api.renamePhoto( photo.id , previous ); await this.reloadIf( photo.id ); },
          redo: async () => { await Api.renamePhoto( photo.id , renamed.title ); await this.reloadIf( photo.id ); },
        } );
        return renamed.title;
      },
    } );
    Dom.swap( Dom.get( "photo-title" ) , title );
    document.title = photo.title + " · " + I18n.get( "app.title" );
  },

  // select: the version to show, if it is still there; else the one showing.
  async reloadIf( id , select ) {
    if ( this.photo && this.photo.id === id ) await this.load( id , select || this.selected );
  },

  // What a version is, in a few words: "Original", the AI model that made
  // it, or what an adjust did.
  describe( version ) {
    if ( version.op === "upload" ) return I18n.get( "photo.original" );
    if ( version.op === "ai" && version.ai ) {
      const model = PhotoEdit.modelLabel( version.ai.provider , version.ai.model );
      const added = version.ai.inputs && version.ai.inputs.length ? PhotoInsert.titleOf( version.ai.inputs[ 0 ].photo_id ) : "";
      if ( version.ai.mode === "insert" ) return I18n.get( "insert.version_insert" ).replace( "{title}" , added ).replace( "{model}" , model );
      if ( version.ai.mode === "blend" ) return I18n.get( "insert.version_blend" ).replace( "{model}" , model );
      if ( version.ai.mode === "swap" ) return I18n.get( "insert.version_swap" ).replace( "{model}" , model );
      if ( version.ai.mode === "cutout" ) return I18n.get( "insert.version_cutout" ).replace( "{model}" , model );
      return I18n.get( "edit.ai_version" ).replace( "{model}" , model );
    }
    if ( version.op === "place" && version.place ) {
      return I18n.get( "insert.version_place" ).replace( "{title}" , PhotoInsert.titleOf( version.place.inputs[ 0 ].photo_id ) );
    }
    const adjust = version.adjust || {};
    const parts = [];
    if ( adjust.crop_width ) parts.push( I18n.get( "photo.did_crop" ) );
    if ( adjust.rotate ) parts.push( I18n.get( "photo.did_rotate" ).replace( "{degrees}" , adjust.rotate ) );
    if ( adjust.flip_horizontal || adjust.flip_vertical ) parts.push( I18n.get( "photo.did_flip" ) );
    if ( adjust.long_edge ) parts.push( I18n.get( "photo.did_resize" ).replace( "{pixels}" , adjust.long_edge ) );
    return parts.length ? parts.join( ", " ) : I18n.get( "photo.did_adjust" );
  },

  // The history as nested lists: each version under the one it came from,
  // oldest first. The selected one is marked; picking another marks it in
  // place, so the list never rebuilds under the pointer.
  tree() {
    const children = {};
    this.photo.versions.forEach( ( version ) => {
      const key = version.parent || "";
      ( children[ key ] = children[ key ] || [] ).push( version );
    } );
    const numbers = {};
    this.photo.versions.forEach( ( version , index ) => { numbers[ version.id ] = index; } );
    const branch = ( parent , nested ) => Dom.el( "ul" , {
      class: "list-unstyled mb-0" + ( nested ? " version-children" : " version-tree" ),
      children: ( children[ parent ] || [] ).map( ( version ) => Dom.el( "li" , { children: [
        this.node( version , numbers[ version.id ] ),
        children[ version.id ] ? branch( version.id , true ) : null,
      ].filter( Boolean ) } ) ),
    } );
    return branch( "" , false );
  },

  node( version , number ) {
    const label = this.describe( version );
    return Dom.el( "button" , {
      class: "version-node",
      attrs: { type: "button" , "data-version": version.id , "aria-label": label },
      on: { click: () => this.select( version.id ) },
      children: [
        Dom.el( "img" , {
          class: "version-thumb",
          attrs: { src: Api.versionImagePath( this.photo.id , version.id , "thumb" ) , alt: "" , loading: "lazy" },
        } ),
        Dom.el( "span" , { class: "d-flex flex-column text-start min-w-0" , children: [
          Dom.el( "span" , { class: "small fw-semibold text-truncate" , text: label } ),
          Dom.el( "span" , { class: "small text-body-secondary text-truncate" , children: [
            document.createTextNode( number === 0 ? "" : "#" + number + " · " ),
            Dom.when( version.created_at ),
          ] } ),
        ] } ),
      ],
    } );
  },

  // Picking a version is looking, not changing: no undo step. The photo
  // remembers it, so it opens there next time.
  select( id ) {
    if ( !this.version( id ) || id === this.selected || PhotoEdit.busy() ) return;
    this.selected = id;
    this.paintSelected();
    Api.setCurrentVersion( this.photo.id , id ).catch( () => {} );
  },

  paintSelected() {
    const version = this.version( this.selected );
    Dom.all( "#photo-tree .version-node" ).forEach( ( node ) => {
      const on = node.getAttribute( "data-version" ) === version.id;
      node.classList.toggle( "active" , on );
      if ( on ) node.setAttribute( "aria-current" , "true" );
      else node.removeAttribute( "aria-current" );
    } );
    const image = Dom.get( "photo-image" );
    image.src = Api.versionImagePath( this.photo.id , version.id , "full" );
    image.alt = this.photo.title;
    Dom.text( Dom.get( "photo-caption" ) , I18n.get( "photo.caption" )
      .replace( "{label}" , this.describe( version ) )
      .replace( "{width}" , version.width )
      .replace( "{height}" , version.height ) + ( this.matchText( version ) ? " · " + this.matchText( version ) : "" ) );
    const download = Dom.get( "photo-download" );
    download.href = Api.fileDownloadPath( version.file_id );
    Dom.show( Dom.get( "photo-delete-version" ) , version.parent !== null );
    const prompt = Dom.get( "photo-prompt" );
    const asked = version.op === "ai" && version.ai && version.ai.prompt;
    Dom.text( prompt , asked ? I18n.get( "edit.prompt_quote" ).replace( "{prompt}" , version.ai.prompt ) : "" );
    Dom.show( prompt , Boolean( asked ) );
    Dom.show( Dom.get( "photo-more" ) , version.op === "ai" && Boolean( version.ai ) );
    this.paintResults( version );
    const number = this.photo.versions.indexOf( version );
    PhotoEdit.shown( this.photo , version , ( number > 0 ? "#" + number + " " : "" ) + this.describe( version ) );
    PhotoInsert.shown( this.photo , version );
    PhotoZoom.shown( this.photo );
    PeopleFaces.paint( this.photo , version );
  },

  // The results of one prompt: AI versions made from the same version with the
  // same service, model and prompt, including any "more like this" added later.
  siblings( version ) {
    if ( version.op !== "ai" || !version.ai ) return [];
    const same = ( other ) => other.op === "ai" && other.ai && other.parent === version.parent
      && other.ai.prompt === version.ai.prompt && other.ai.provider === version.ai.provider && other.ai.model === version.ai.model
      && ( other.ai.mode || "" ) === ( version.ai.mode || "" )
      && JSON.stringify( [ other.ai.inputs || [] , other.ai.box || null ] ) === JSON.stringify( [ version.ai.inputs || [] , version.ai.box || null ] );
    return this.photo.versions.filter( same );
  },

  // Side by side under the photo when there are two or more to compare. Each
  // can be looked at, or kept with the others deleted (one undo step).
  // "face match 0.62" for a result scored against the person from People
  // it added or fixed, or "".
  matchText( version ) {
    const score = version.ai && version.ai.identity;
    if ( score === null || score === undefined ) return "";
    return I18n.get( score < 0.35 ? "insert.match_low" : "insert.match" ).replace( "{score}" , Math.round( score * 100 ) + "%" );
  },

  paintResults( version ) {
    // The best likeness first, where results were scored.
    const scored = ( each ) => ( each.ai && typeof each.ai.identity === "number" ? each.ai.identity : -1 );
    const group = this.siblings( version ).sort( ( a , b ) => scored( b ) - scored( a ) );
    const holder = Dom.get( "photo-results" );
    Dom.show( holder , group.length > 1 );
    if ( group.length < 2 ) {
      Dom.clear( Dom.get( "photo-results-grid" ) );
      return;
    }
    Dom.swap( Dom.get( "photo-results-grid" ) , ...group.map( ( each , index ) => Dom.el( "div" , {
      class: "col",
      attrs: { "data-key": each.id },
      children: [
        Dom.el( "button" , {
          class: "result-pick" + ( each.id === version.id ? " active" : "" ),
          attrs: { type: "button" , "aria-label": this.describe( each ) + " " + ( index + 1 ) , "aria-current": each.id === version.id ? "true" : "false" },
          on: { click: () => this.select( each.id ) },
          children: [ Dom.el( "img" , {
            class: "result-thumb",
            attrs: { src: Api.versionImagePath( this.photo.id , each.id , "thumb" ) , alt: "" , loading: "lazy" },
          } ) ],
        } ),
        this.matchText( each ) ? Dom.el( "div" , {
          class: "small text-center mt-1 " + ( scored( each ) < 0.35 ? "text-danger" : "text-body-secondary" ),
          text: this.matchText( each ),
        } ) : null,
        Dom.el( "button" , {
          class: "btn btn-sm btn-outline-success w-100 mt-1 text-truncate",
          attrs: { type: "button" , "data-write": "" , title: I18n.get( "edit.keep_only_title" ) },
          children: [
            Dom.el( "i" , { class: "bi bi-check2" , attrs: { "aria-hidden": "true" } } ),
            document.createTextNode( " " + I18n.get( "edit.keep_only" ) ),
          ],
          on: { click: () => this.keepOnly( each , group ) },
        } ),
      ].filter( Boolean ),
    } ) ) );
  },

  async keepOnly( keep , group ) {
    const photo = this.photo;
    const others = group.filter( ( each ) => each.id !== keep.id );
    let after = null;
    try {
      for ( const each of others ) after = await Api.deleteVersion( photo.id , each.id );
    } catch ( error ) {
      App.showError( error.message );
    }
    if ( after ) this.show( after , keep.id );
    Api.setCurrentVersion( photo.id , keep.id ).catch( () => {} );
    Undo.record( {
      label: I18n.get( "undo.kept_one" ),
      toast: true,
      screen: null,
      undo: async () => {
        let back = null;
        for ( const each of others ) back = await Api.restoreVersion( photo.id , each.id ).catch( () => back );
        if ( back ) this.showIf( back , keep.id );
      },
      redo: async () => {
        let back = null;
        for ( const each of others ) back = await Api.deleteVersion( photo.id , each.id ).catch( () => back );
        if ( back ) this.showIf( back , keep.id );
      },
    } );
  },

  // Crop, rotate, resize: a new version under the selected one.
  adjust() {
    if ( PhotoEdit.busy() ) return;
    const photo = this.photo;
    const parent = this.version( this.selected );
    PhotoAdjust.open( photo , parent , async ( result ) => {
      const name = photo.title + "-" + ( photo.versions.length + 1 ) + result.extension;
      const image = await PhotoImages.prepare( result.blob , name , result.progress , null , result.canvas );
      let made;
      try {
        made = await Api.addVersion( photo.id , Object.assign( { parent_id: parent.id , op: "adjust" , adjust: result.adjust } , image ) );
      } catch ( error ) {
        await Api.deleteFile( image.file_id ).catch( () => {} );
        await Api.deleteFile( image.thumb_id ).catch( () => {} );
        throw error;
      }
      this.show( made , made.version_id );
      Undo.record( {
        label: I18n.get( "undo.version_added" ),
        screen: null,
        undo: async () => { const back = await Api.deleteVersion( photo.id , made.version_id ); this.showIf( back , parent.id ); },
        redo: async () => { const back = await Api.restoreVersion( photo.id , made.version_id ); this.showIf( back , made.version_id ); },
      } );
    } );
  },

  // An undo's answer, shown only if that photo is still the one on screen.
  showIf( photo , select ) {
    if ( this.photo && this.photo.id === photo.id ) this.show( photo , select );
  },

  // The selected version and everything made from it, with undo.
  async deleteVersion() {
    if ( PhotoEdit.busy() ) return;
    const photo = this.photo;
    const version = this.version( this.selected );
    if ( !version || version.parent === null ) return;
    const after = await Api.deleteVersion( photo.id , version.id ).catch( ( error ) => { App.showError( error.message ); } );
    if ( !after ) return;
    this.show( after , version.parent );
    Undo.record( {
      label: I18n.get( "undo.version_deleted" ),
      toast: true,
      screen: null,
      undo: async () => { const back = await Api.restoreVersion( photo.id , version.id ); this.showIf( back , version.id ); },
      redo: async () => { const back = await Api.deleteVersion( photo.id , version.id ); this.showIf( back , version.parent ); },
    } );
  },

  async deletePhoto() {
    if ( PhotoEdit.busy() ) return;
    const photo = this.photo;
    try {
      await Api.deletePhoto( photo.id );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    this.photo = null;
    Nav.go( "/photos" );
    Undo.record( {
      label: I18n.get( "undo.photo_deleted" ),
      toast: true,
      screen: null,
      undo: async () => { await Api.restorePhoto( photo.id ); Nav.go( "/photos/" + photo.id ); },
      redo: async () => { await Api.deletePhoto( photo.id ); Nav.go( "/photos" ); },
    } );
  },
};
