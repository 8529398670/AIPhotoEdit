// People (/people): the faces the server found in your photos, grouped into
// the people they belong to; and one person (/people/<id>), where you name
// them, say how they look, star the faces sent to AI as their likeness, pick
// a full-body photo, and fix faces that are not them. See app/routes/people.py.
//
// On the photo page (photo.js) the faces show as boxes: PeopleFaces.
const People = {
  me: null,
  list: null,
  person: null,
  close: 0.3,

  init( me ) {
    this.me = me;
    if ( me.files_enabled === false ) return;
    Dom.show( Dom.get( "people-panel" ) , true );
    PeopleFaces.init();
    FaceSwap.init();
    Dom.show( Dom.get( "person-panel" ) , true );
    Dom.onPress( Dom.get( "people-regroup" ) , () => this.regroup() );
    Dom.onPress( Dom.get( "person-description-save" ) , () => this.saveDescription() );
    Dom.onPress( Dom.get( "person-merge-go" ) , () => this.merge() );
    Dom.get( "people-add-form" ).addEventListener( "submit" , ( event ) => { event.preventDefault(); this.addPerson(); } );
    Dom.onPress( Dom.get( "person-delete" ) , () => this.remove() );
    Dom.get( "person-upload" ).addEventListener( "change" , ( event ) => this.upload( event.target ) );
    Dom.onPress( Dom.get( "person-pick" ) , () => PersonPhotos.open() );
    Dom.get( "person-match-by" ).addEventListener( "change" , ( event ) => this.change( { match_by: event.target.value } )
      .then( () => Dom.toast( I18n.get( "people.match_saved" ) , "ok" ) )
      .catch( ( error ) => App.showError( error.message ) ) );
    Dom.get( "person-close" ).addEventListener( "input" , ( event ) => {
      this.close = Number( event.target.value );
      clearTimeout( this.closeTimer );
      this.closeTimer = setTimeout( () => this.open( this.person.person.id ) , 250 );
    } );
    PersonPhotos.init();
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen === "people" ) this.refresh();
      if ( event.detail.screen === "person" ) this.open( Nav.param );
    } );
  },

  cropPath( faceId ) {
    return "/api/faces/" + encodeURIComponent( faceId ) + "/crop";
  },

  face( faceId , extra ) {
    return Dom.el( "img" , {
      class: "person-face" + ( extra ? " " + extra : "" ),
      attrs: { src: this.cropPath( faceId ) , alt: "" , loading: "lazy" , decoding: "async" },
    } );
  },

  // --- all people -----------------------------------------------------------

  async refresh() {
    try {
      this.list = await Api.request( "/api/people" );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    const list = this.list;
    const status = Dom.get( "people-status" );
    if ( !list.on ) Dom.text( status , I18n.get( "people.off" ).replace( "{reason}" , list.off_reason ) );
    else if ( list.waiting ) Dom.text( status , I18n.get( "people.waiting" ).replace( "{count}" , list.waiting ) );
    Dom.show( status , !list.on || list.waiting > 0 );
    const named = list.people.filter( ( person ) => person.name );
    const suggested = list.people.filter( ( person ) => !person.name );
    Dom.swap( Dom.get( "people-named" ) , ...named.map( ( person ) => this.tile( person ) ) );
    Dom.swap( Dom.get( "people-suggested" ) , ...suggested.map( ( person ) => this.tile( person ) ) );
    Dom.show( Dom.get( "people-named-empty" ) , named.length === 0 );
    Dom.text( Dom.get( "people-others" ) , I18n.get( "people.others" ).replace( "{count}" , list.others ) );
    Dom.show( Dom.get( "people-others" ) , list.others > 0 );
    // Still scanning: look again shortly, while this screen is up.
    clearTimeout( this.again );
    if ( list.on && list.waiting > 0 ) {
      this.again = setTimeout( () => { if ( location.pathname === "/people" ) this.refresh(); } , 5000 );
    }
  },

  tile( person ) {
    return Dom.el( "div" , { class: "person-tile-col" , children: [
      Dom.el( "a" , {
        class: "d-block text-center text-reset text-decoration-none person-tile",
        attrs: { href: "/people/" + person.id },
        children: [
          person.cover ? this.face( person.cover ) : Dom.el( "div" , { class: "person-face" } ),
          Dom.el( "div" , {
            class: "small mt-1 text-truncate" + ( person.name ? " fw-semibold" : " text-body-secondary" ),
            text: person.name || I18n.get( "people.unnamed" ),
          } ),
          Dom.el( "div" , { class: "small text-body-secondary" , text: String( person.faces ) } ),
        ],
      } ),
    ] } );
  },

  async addPerson() {
    const input = Dom.get( "people-add-name" );
    const name = input.value.trim();
    if ( !name ) return;
    let detail;
    try {
      detail = await Api.post( "/api/people" , { name: name } );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    input.value = "";
    Dom.toast( I18n.get( "people.added_person" ).replace( "{name}" , name ) , "ok" );
    Nav.go( "/people/" + detail.person.id );
  },

  async regroup() {
    try {
      const list = await Api.post( "/api/people/regroup" );
      Dom.toast( I18n.get( "people.regrouped" ).replace( "{count}" , list.people.length ) , "ok" );
    } catch ( error ) {
      App.showError( error.message );
    }
    await this.refresh();
  },

  // --- one person -----------------------------------------------------------

  path( personId ) {
    return "/api/people/" + encodeURIComponent( personId );
  },

  async open( personId ) {
    if ( !personId ) return;
    let detail;
    try {
      [ detail , this.list ] = await Promise.all( [ Api.request( this.path( personId ) + "?close=" + this.close ) , Api.request( "/api/people" ) ] );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    this.show( detail );
  },

  show( detail ) {
    this.person = detail;
    const person = detail.person;
    const cover = Dom.get( "person-cover" );
    if ( person.cover ) cover.src = this.cropPath( person.cover );
    Dom.show( cover , Boolean( person.cover ) );
    Dom.swap( Dom.get( "person-name" ) , Dom.editable( person.name , {
      label: I18n.get( "people.name_label" ),
      placeholder: I18n.get( "people.unnamed" ),
      maxLength: 80,
      optional: true,
      save: async ( name ) => {
        await this.change( { name: name } );
        Dom.toast( I18n.get( "people.renamed" ) , "ok" );
        return true;
      },
    } ) );
    Dom.text( Dom.get( "person-count" ) , I18n.get( "people.faces" ).replace( "{count}" , person.faces ).replace( "{photos}" , person.photos ) );
    Dom.get( "person-description" ).value = person.description;
    document.title = ( person.name || I18n.get( "people.unnamed" ) ) + " · " + I18n.get( "app.title" );
    Dom.get( "person-match-by" ).value = person.match_by;
    Dom.show( Dom.get( "person-empty" ) , detail.faces.length === 0 );
    this.paintMerge();
    this.paintBody();
    this.paintMaybe();
    Dom.swap( Dom.get( "person-faces" ) , ...detail.faces.map( ( face ) => this.faceTile( face ) ) );
  },

  displayName() {
    return this.person.person.name || I18n.get( "people.unnamed" );
  },

  async remove() {
    const here = this.person.person;
    if ( !await Dom.confirm( I18n.get( "people.delete_confirm" ).replace( "{name}" , this.displayName() ) ) ) return;
    try {
      await Api.post( this.path( here.id ) + "/delete" );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    Dom.toast( I18n.get( "people.deleted" ) , "ok" );
    Nav.go( "/people" );
  },

  // --- teaching it ----------------------------------------------------------

  addStatus( text ) {
    Dom.text( Dom.get( "person-add-status" ) , text );
  },

  async upload( input ) {
    const picked = Array.from( input.files || [] ).filter( ( file ) => !file.type || file.type.startsWith( "image/" ) );
    input.value = "";
    if ( !picked.length ) return;
    const ids = [];
    let reason = "";
    for ( const file of picked ) {
      const progress = ( sent , total ) => this.addStatus( I18n.get( "people.uploading" ).replace( "{name}" , file.name )
        .replace( "{percent}" , String( total ? Math.floor( sent * 100 / total ) : 100 ) ) );
      try {
        progress( 0 , file.size );
        const image = await PhotoImages.prepare( file , file.name , progress );
        const photo = await Api.createPhoto( Object.assign( { title: PhotoImages.titleOf( file.name ) } , image ) );
        ids.push( photo.id );
      } catch ( error ) {
        reason = error.message;
      }
    }
    if ( reason ) App.showError( reason );
    if ( ids.length ) await this.addPhotos( ids );
    else this.addStatus( "" );
  },

  async addPhotos( photoIds ) {
    const personId = this.person.person.id;
    this.addStatus( I18n.get( "people.adding" ).replace( "{count}" , photoIds.length ) );
    let reply;
    try {
      reply = await Api.post( this.path( personId ) + "/photos" , { photo_ids: photoIds } );
    } catch ( error ) {
      this.addStatus( "" );
      App.showError( error.message );
      return;
    }
    const parts = [ I18n.get( "people.add_result" ).replace( "{added}" , reply.added ) ];
    if ( reply.already ) parts.push( I18n.get( "people.add_already" ).replace( "{count}" , reply.already ) );
    if ( reply.none.length ) parts.push( I18n.get( "people.add_none" ).replace( "{count}" , reply.none.length ) );
    this.addStatus( parts.join( " " ) );
    this.show( reply.detail );
    this.paintUnsure( reply.unsure );
  },

  // Photos with several faces where it could not tell: she clicks the one.
  paintUnsure( unsure ) {
    const rows = unsure.map( ( photo ) => {
      const row = Dom.el( "div" , { class: "d-flex flex-wrap align-items-center gap-2 mb-2" } );
      const buttons = photo.faces.map( ( face ) => Dom.el( "button" , {
        class: "btn p-0 border-0",
        attrs: { type: "button" },
        children: [ this.face( face.id , "person-face-sm" ) ],
        on: { click: async () => {
          try {
            await Api.post( "/api/faces/" + encodeURIComponent( face.id ) + "/move" , { person_id: this.person.person.id } );
          } catch ( error ) {
            App.showError( error.message );
            return;
          }
          row.remove();
          await this.open( this.person.person.id );
        } },
      } ) );
      Dom.swap( row , Dom.el( "span" , { class: "small me-2" , text: I18n.get( "people.unsure" )
        .replace( "{name}" , this.displayName() ).replace( "{title}" , photo.photo_title ) } ) , ...buttons );
      return row;
    } );
    Dom.swap( Dom.get( "person-unsure" ) , ...rows );
  },

  paintMaybe() {
    const detail = this.person;
    Dom.get( "person-close" ).value = String( detail.close );
    Dom.show( Dom.get( "person-maybe-box" ) , detail.faces.length > 0 );
    Dom.text( Dom.get( "person-maybe-count" ) , I18n.get( "people.maybe_count" )
      .replace( "{shown}" , detail.maybe.length ).replace( "{total}" , detail.maybe_total ) );
    Dom.swap( Dom.get( "person-maybe" ) , ...detail.maybe.map( ( face ) => this.maybeTile( face ) ) );
  },

  maybeTile( face ) {
    const answer = ( action ) => this.faceAction( face , action , { person_id: this.person.person.id } );
    return Dom.el( "div" , { class: "person-tile-col" , children: [
      Dom.el( "a" , { attrs: { href: "/photos/" + face.photo_id , title: face.photo_title + " · " + face.likeness.toFixed( 2 ) } , children: [ this.face( face.id , "w-100" ) ] } ),
      Dom.el( "div" , { class: "d-flex gap-1 mt-1" , attrs: { "data-write": "" } , children: [
        Dom.el( "button" , { class: "btn btn-sm btn-outline-success flex-grow-1 px-1" , text: I18n.get( "people.yes" ) , attrs: { type: "button" } , on: { click: () => answer( "move" ) } } ),
        Dom.el( "button" , { class: "btn btn-sm btn-outline-secondary px-2" , text: I18n.get( "people.no" ) , attrs: { type: "button" } , on: { click: () => answer( "not" ) } } ),
      ] } ),
    ] } );
  },

  async change( fields ) {
    const detail = await Api.post( this.path( this.person.person.id ) , fields );
    this.show( detail );
    return detail;
  },

  async saveDescription() {
    try {
      await this.change( { description: Dom.get( "person-description" ).value } );
      Dom.toast( I18n.get( "people.described" ) , "ok" );
    } catch ( error ) {
      App.showError( error.message );
    }
  },

  others() {
    const id = this.person.person.id;
    return ( this.list ? this.list.people : [] ).filter( ( person ) => person.id !== id );
  },

  label( person ) {
    return ( person.name || I18n.get( "people.unnamed" ) ) + " (" + person.faces + ")";
  },

  paintMerge() {
    const select = Dom.get( "person-merge" );
    const options = [ Dom.el( "option" , { text: I18n.get( "people.merge_pick" ) , attrs: { value: "" } } ) ];
    this.others().forEach( ( person ) => options.push( Dom.el( "option" , { text: this.label( person ) , attrs: { value: person.id } } ) ) );
    Dom.swap( select , ...options );
  },

  // Merging keeps the named one: folding a suggestion into Grandma keeps
  // Grandma, whichever page it is done from.
  async merge() {
    const otherId = Dom.get( "person-merge" ).value;
    if ( !otherId ) return;
    const here = this.person.person;
    const other = this.others().find( ( person ) => person.id === otherId );
    const keepHere = Boolean( here.name ) || !( other && other.name );
    const keep = keepHere ? here.id : otherId;
    const fold = keepHere ? otherId : here.id;
    try {
      await Api.post( this.path( keep ) + "/merge" , { other_id: fold } );
      Dom.toast( I18n.get( "people.merged" ) , "ok" );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    if ( keep === here.id ) await this.open( here.id );
    else Nav.go( "/people/" + keep );
  },

  // The photos they are in, to pick the full-body one from.
  paintBody() {
    const person = this.person.person;
    const seen = new Map();
    this.person.faces.forEach( ( face ) => {
      if ( !face.ignored && !seen.has( face.photo_id ) ) seen.set( face.photo_id , face );
    } );
    const tiles = Array.from( seen.values() ).slice( 0 , 12 ).map( ( face ) => {
      const chosen = person.body && person.body.photo_id === face.photo_id;
      return Dom.el( "button" , {
        class: "btn p-0 person-body-tile" + ( chosen ? " active" : "" ),
        attrs: { type: "button" , title: face.photo_title , "aria-pressed": chosen ? "true" : "false" },
        children: [ Dom.el( "img" , { attrs: { src: Api.versionImagePath( face.photo_id , face.version_id , "thumb" ) , alt: face.photo_title , loading: "lazy" } } ) ],
        on: { click: () => this.change( chosen ? { clear_body: true } : { body: { photo_id: face.photo_id , version_id: face.version_id } } ).catch( ( error ) => App.showError( error.message ) ) },
      } );
    } );
    if ( !person.body ) tiles.unshift( Dom.el( "div" , { class: "small text-body-secondary w-100" , text: I18n.get( "people.body_none" ) } ) );
    Dom.swap( Dom.get( "person-body" ) , ...tiles );
  },

  faceTile( face ) {
    const name = face.photo_title;
    const star = Dom.el( "button" , {
      class: "btn btn-sm person-star" + ( face.ref ? " active" : "" ),
      attrs: { type: "button" , "data-write": "" , title: I18n.get( face.ref ? "people.unstar" : "people.star" ) , "aria-pressed": face.ref ? "true" : "false" },
      children: [ Dom.el( "i" , { class: "bi " + ( face.ref ? "bi-star-fill" : "bi-star" ) , attrs: { "aria-hidden": "true" } } ) ],
      on: { click: () => this.toggleStar( face ) },
    } );
    const items = [
      Dom.el( "a" , { text: I18n.get( "people.open_photo" ) , attrs: { href: "/photos/" + face.photo_id } } ),
      Dom.el( "button" , { text: I18n.get( "people.not_them" ) , attrs: { type: "button" } , on: { click: () => this.faceAction( face , "split" ) } } ),
      Dom.el( "button" , {
        text: I18n.get( face.ignored ? "people.keep" : "people.ignore" ), attrs: { type: "button" },
        on: { click: () => this.faceAction( face , "ignore" , { ignored: !face.ignored } ) },
      } ),
    ];
    this.others().filter( ( person ) => person.name ).forEach( ( person ) => {
      items.push( Dom.el( "button" , {
        text: I18n.get( "people.move_to" ) + " " + person.name, attrs: { type: "button" },
        on: { click: () => this.faceAction( face , "move" , { person_id: person.id } ) },
      } ) );
    } );
    return Dom.el( "div" , { class: "person-tile-col" , children: [
      Dom.el( "div" , { class: "person-face-tile" + ( face.ignored ? " opacity-50" : "" ) , children: [
        Dom.el( "a" , { attrs: { href: "/photos/" + face.photo_id , title: name } , children: [ this.face( face.id , "w-100" ) ] } ),
        Dom.el( "div" , { class: "d-flex align-items-center gap-1 mt-1" , children: [
          star,
          Dom.el( "div" , { class: "small text-truncate flex-grow-1" , text: face.ignored ? I18n.get( "people.ignored" ) : name } ),
          Dom.el( "div" , { attrs: { "data-write": "" } , children: [ Dom.rowMenu( name , items ) ] } ),
        ] } ),
      ] } ),
    ] } );
  },

  // Her own picks are kept as she made them; unstarring one the server
  // chose by itself turns what is shown into her own list, minus that one.
  async toggleStar( face ) {
    const picked = this.person.person.picked;
    const shown = this.person.person.refs;
    let next;
    if ( !face.ref ) next = [ ...picked , face.id ];
    else if ( picked.includes( face.id ) ) next = picked.filter( ( id ) => id !== face.id );
    else next = shown.filter( ( id ) => id !== face.id );
    if ( next.length > 5 ) {
      Dom.toast( I18n.get( "people.ref_limit" ) , "error" );
      return;
    }
    try {
      await this.change( { refs: next } );
    } catch ( error ) {
      App.showError( error.message );
    }
  },

  async faceAction( face , action , body ) {
    try {
      await Api.post( "/api/faces/" + encodeURIComponent( face.id ) + "/" + action , body || {} );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    await this.open( this.person.person.id );
  },
};

// Picking which of her photos a person is in, many at once.
const PersonPhotos = {
  chosen: new Set(),

  init() {
    Dom.onPress( Dom.get( "person-pick-go" ) , () => this.go() );
  },

  modal() {
    return bootstrap.Modal.getOrCreateInstance( Dom.get( "person-pick-modal" ) );
  },

  paintGo() {
    const go = Dom.get( "person-pick-go" );
    go.disabled = this.chosen.size === 0;
    Dom.text( go , I18n.get( "people.pick_go" ).replace( "{count}" , this.chosen.size ) );
  },

  async open() {
    this.chosen = new Set();
    Dom.text( Dom.get( "person-pick-title" ) , I18n.get( "people.pick_title" ).replace( "{name}" , People.displayName() ) );
    this.paintGo();
    const status = Dom.get( "person-pick-status" );
    const grid = Dom.get( "person-pick-grid" );
    Dom.swap( grid );
    Dom.text( status , I18n.get( "people.pick_loading" ) );
    Dom.show( status , true );
    this.modal().show();
    let reply;
    try {
      reply = await Api.photos( 0 , { limit: 200 } );
    } catch ( error ) {
      Dom.text( status , error.message );
      return;
    }
    const already = new Set( People.person.faces.map( ( face ) => face.photo_id ) );
    const photos = reply.photos.filter( ( photo ) => !already.has( photo.id ) );
    Dom.text( status , photos.length ? "" : I18n.get( "people.pick_none" ) );
    Dom.show( status , !photos.length );
    Dom.swap( grid , ...photos.map( ( photo ) => {
      const button = Dom.el( "button" , {
        class: "btn p-0 w-100 border border-3 border-transparent rounded overflow-hidden",
        attrs: { type: "button" , title: photo.title , "aria-pressed": "false" },
        children: [ Dom.el( "img" , { class: "w-100 d-block" , attrs: { src: Api.versionImagePath( photo.id , photo.current , "thumb" ) , alt: photo.title , loading: "lazy" } } ) ],
        on: { click: () => {
          const on = !this.chosen.has( photo.id );
          if ( on ) this.chosen.add( photo.id ); else this.chosen.delete( photo.id );
          button.classList.toggle( "border-primary" , on );
          button.classList.toggle( "border-transparent" , !on );
          button.setAttribute( "aria-pressed" , on ? "true" : "false" );
          this.paintGo();
        } },
      } );
      return Dom.el( "div" , { class: "col" , children: [ button ] } );
    } ) );
  },

  async go() {
    const ids = Array.from( this.chosen );
    if ( !ids.length ) return;
    this.modal().hide();
    await People.addPhotos( ids );
  },
};

// The faces on the photo page: a box on each, named on hover, opening the
// person. Shown only on versions the same shape as the first, where the
// boxes still fit.
const PeopleFaces = {
  photoId: "",
  data: null,
  showing: false,

  init() {
    const toggle = Dom.get( "photo-faces-toggle" );
    toggle.addEventListener( "click" , () => {
      this.showing = !this.showing;
      toggle.setAttribute( "aria-pressed" , String( this.showing ) );
      toggle.classList.toggle( "active" , this.showing );
      if ( Photo.photo ) this.paint( Photo.photo , Photo.version( Photo.selected ) );
    } );
  },

  async load( photo ) {
    this.photoId = photo.id;
    this.data = null;
    try {
      this.data = await Api.request( "/api/photos/" + encodeURIComponent( photo.id ) + "/faces" );
    } catch ( error ) {
      this.data = null;
    }
    if ( this.photoId === photo.id ) this.paint( photo );
  },

  fits( photo , version ) {
    const first = photo.versions.find( ( each ) => each.id === ( this.data && this.data.version_id ) );
    if ( !first || !version ) return false;
    return Math.abs( first.width / first.height - version.width / version.height ) < 0.03;
  },

  paint( photo , version ) {
    const layer = Dom.get( "photo-faces" );
    if ( !layer ) return;
    const shown = version || ( photo && photo.versions.find( ( each ) => each.id === photo.current ) );
    const boxes = this.data && this.showing && this.fits( photo , shown ) ? this.data.faces : [];
    Dom.swap( layer , ...boxes.map( ( face ) => {
      const name = this.data.names[ face.person_id ] || I18n.get( "people.unnamed" );
      return Dom.el( "a" , {
        class: "photo-face-box",
        on: { click: ( event ) => { event.preventDefault(); FaceSwap.open( face , name ); } },
        attrs: {
          href: "/people/" + face.person_id,
          title: name,
          "aria-label": name,
          style: "left:" + ( face.box.x * 100 ) + "%;top:" + ( face.box.y * 100 ) + "%;width:" + ( face.box.w * 100 ) + "%;height:" + ( face.box.h * 100 ) + "%",
        },
        children: [ Dom.el( "span" , { class: "photo-face-name" , text: name } ) ],
      } );
    } ) );
    Dom.show( layer , boxes.length > 0 );
    Dom.show( Dom.get( "photo-faces-toggle" ) , Boolean( this.data && this.data.faces.length && this.fits( photo , shown ) ) );
  },
};

// Swapping one face in the photo for the same person's face from another
// photo: the better smile. The person's faces elsewhere are offered,
// smiling ones first (mouth width against their own usual), and the swap
// is an AI edit (mode swap) on the version showing.
const FaceSwap = {
  face: null,
  chosen: null,

  init() {
    Dom.get( "photo-swap-close" ).addEventListener( "click" , () => this.close() );
    Dom.onPress( Dom.get( "photo-swap-go" ) , () => this.run() );
  },

  close() {
    this.face = null;
    this.chosen = null;
    Dom.show( Dom.get( "photo-swap" ) , false );
  },

  async open( face , name ) {
    this.face = face;
    this.chosen = null;
    Dom.get( "photo-swap-face" ).src = People.cropPath( face.id );
    Dom.text( Dom.get( "photo-swap-title" ) , name );
    Dom.get( "photo-swap-person" ).href = "/people/" + face.person_id;
    Dom.get( "photo-swap-go" ).disabled = true;
    Dom.show( Dom.get( "photo-swap" ) , true );
    let detail;
    try {
      detail = await Api.request( "/api/people/" + encodeURIComponent( face.person_id ) );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    if ( this.face !== face ) return;
    const others = detail.faces.filter( ( each ) => each.photo_id !== face.photo_id && !each.ignored );
    const smiles = others.map( ( each ) => each.smile ).filter( ( value ) => value > 0 ).sort( ( a , b ) => a - b );
    const usual = smiles.length ? smiles[ Math.floor( smiles.length / 2 ) ] : 0;
    others.sort( ( a , b ) => ( b.smile - a.smile ) || ( b.quality - a.quality ) );
    Dom.text( Dom.get( "photo-swap-hint" ) , I18n.get( others.length ? "swap.hint" : "swap.none" ) );
    Dom.swap( Dom.get( "photo-swap-list" ) , ...others.slice( 0 , 16 ).map( ( each ) => {
      const button = Dom.el( "button" , {
        class: "btn p-0 swap-pick text-center",
        attrs: { type: "button" , title: each.photo_title },
        children: [
          Dom.el( "img" , { class: "person-face w-100" , attrs: { src: People.cropPath( each.id ) , alt: each.photo_title , loading: "lazy" } } ),
          Dom.el( "div" , { class: "small text-truncate" , text: usual && each.smile > usual * 1.06 ? I18n.get( "swap.smile" ) : each.photo_title } ),
        ],
        on: { click: () => {
          this.chosen = each;
          Dom.all( "#photo-swap-list .swap-pick" ).forEach( ( other ) => other.classList.toggle( "active" , other === button ) );
          Dom.get( "photo-swap-go" ).disabled = false;
        } },
      } );
      return button;
    } ) );
  },

  // The face's box padded, so the new face can sit naturally with the hair.
  padded( box ) {
    const pad = 0.3;
    const x = Math.max( 0 , box.x - box.w * pad );
    const y = Math.max( 0 , box.y - box.h * pad );
    return { x: x , y: y , w: Math.min( 1 - x , box.w * ( 1 + 2 * pad ) ) , h: Math.min( 1 - y , box.h * ( 1 + 2 * pad ) ) };
  },

  async run() {
    if ( !this.face || !this.chosen || !Photo.photo ) return;
    const service = PhotoEdit.service();
    const model = PhotoEdit.model();
    if ( !service || !model ) return;
    if ( model.max_images < 2 ) {
      Dom.toast( I18n.get( "swap.need_images" ).replace( "{model}" , model.label ) , "error" );
      return;
    }
    await PhotoEdit.start( {
      version_id: Photo.selected,
      provider: service.id,
      model: model.id,
      prompt: "",
      count: PhotoInsert.count(),
      mode: "swap",
      inputs: [ { photo_id: this.chosen.photo_id , version_id: this.chosen.version_id } ],
      box: this.padded( this.face.box ),
      person_id: this.face.person_id,
    } );
    this.close();
  },
};
