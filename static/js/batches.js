// Batches (/batches): folders and image files on the server's own disk,
// scanned in the background for faces and grouped into people; one batch
// (/batches#<id>); and one person in it (/batches#<id>/<person>), whose photos
// are pulled out as a copy in a folder or a zip. See app/routes/batches.py.
//
// The batch and the person are in the URL's hash, so Back, reload and a pasted
// link land on the same place while the path stays /batches.
const Batches = {
  me: null,
  batchId: "",
  personId: "",
  detail: null,
  person: null,
  // The ids of the images ticked now.
  picked: new Set(),
  boxes: new Map(),
  accounts: [],
  working: false,
  again: 0,

  init( me ) {
    this.me = me;
    if ( !me.batches_enabled ) return;
    Dom.show( Dom.get( "batches-panel" ) , true );
    Dom.get( "batches-new-form" ).addEventListener( "submit" , ( event ) => { event.preventDefault(); this.create(); } );
    Dom.onPress( Dom.get( "batch-scan" ) , () => this.scan() );
    Dom.onPress( Dom.get( "batch-delete" ) , () => this.remove() );
    Dom.onPress( Dom.get( "batch-sources-save" ) , () => this.saveSources() );
    Dom.get( "batch-scope" ).addEventListener( "change" , ( event ) => this.changeScope( event.target ) );
    Dom.onPress( Dom.get( "batch-person-wide" ) , () => this.makeWide() );
    Dom.onPress( Dom.get( "batch-person-merge-go" ) , () => this.merge() );
    Dom.get( "batch-close" ).addEventListener( "input" , ( event ) => this.slide( Number( event.target.value ) ) );
    Dom.onPress( Dom.get( "batch-select-all" ) , () => this.pickAll( true ) );
    Dom.onPress( Dom.get( "batch-select-none" ) , () => this.pickAll( false ) );
    Dom.onPress( Dom.get( "batch-copy" ) , () => this.copy() );
    Dom.onPress( Dom.get( "batch-zip" ) , () => this.zip() );
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen === "batches" ) this.route();
      else clearTimeout( this.again );
    } );
  },

  // --- where we are ---------------------------------------------------------

  go( batchId , personId ) {
    const hash = batchId ? "#" + batchId + ( personId ? "/" + personId : "" ) : "";
    window.history.pushState( null , "" , "/batches" + hash );
    this.route();
  },

  route() {
    clearTimeout( this.again );
    const [ batchId , personId ] = location.hash.replace( /^#/ , "" ).split( "/" );
    this.batchId = batchId || "";
    this.personId = personId || "";
    Dom.show( Dom.get( "batches-list-view" ) , !this.batchId );
    Dom.show( Dom.get( "batch-view" ) , Boolean( this.batchId ) && !this.personId );
    Dom.show( Dom.get( "batch-person-view" ) , Boolean( this.batchId ) && Boolean( this.personId ) );
    if ( !this.batchId ) return this.refresh();
    if ( this.personId ) return this.openPerson();
    return this.openBatch();
  },

  path( batchId ) {
    return "/api/batches/" + encodeURIComponent( batchId || this.batchId );
  },

  fail( error ) {
    App.showError( error.message );
  },

  // --- all batches ----------------------------------------------------------

  async refresh() {
    let reply;
    try {
      reply = await Api.request( "/api/batches" );
    } catch ( error ) {
      this.fail( error );
      return;
    }
    const off = Dom.get( "batches-off" );
    Dom.text( off , I18n.get( "batches.off" ).replace( "{reason}" , reply.off_reason ) );
    Dom.show( off , !reply.on );
    Dom.swap( Dom.get( "batches-list" ) , ...reply.batches.map( ( batch ) => this.card( batch ) ) );
    Dom.show( Dom.get( "batches-empty" ) , reply.batches.length === 0 );
    if ( reply.batches.some( ( batch ) => this.busy( batch ) ) ) {
      this.again = setTimeout( () => { if ( !this.batchId && location.pathname === "/batches" ) this.refresh(); } , 2000 );
    }
  },

  busy( batch ) {
    return batch.status === "queued" || batch.status === "scanning";
  },

  statusText( batch ) {
    const text = I18n.get( "batches.status_" + batch.status );
    if ( this.busy( batch ) && batch.total > 0 ) return text + " " + batch.done + "/" + batch.total;
    return text;
  },

  card( batch ) {
    const tone = batch.status === "failed" ? "danger" : batch.status === "done" ? "success" : "secondary";
    return Dom.el( "div" , { class: "col-12 col-md-6 col-xl-4" , children: [
      Dom.el( "a" , {
        class: "card h-100 text-reset text-decoration-none",
        attrs: { href: "/batches#" + batch.id },
        on: { click: ( event ) => { event.preventDefault(); this.go( batch.id ); } },
        children: [ Dom.el( "div" , { class: "card-body" , children: [
          Dom.el( "div" , { class: "d-flex align-items-start gap-2" , children: [
            Dom.el( "div" , { class: "fw-semibold text-truncate me-auto" , text: batch.name } ),
            Dom.badge( this.statusText( batch ) , tone ),
          ] } ),
          Dom.el( "div" , { class: "small text-body-secondary mt-1" , text:
            I18n.get( "batches.counts" ).replace( "{images}" , batch.images ).replace( "{faces}" , batch.faces ) } ),
          Dom.el( "div" , { class: "small text-body-secondary" , text:
            I18n.get( batch.people_scope === "batch" ? "batches.scope_batch" : "batches.scope_account" ) } ),
        ] } ) ],
      } ),
    ] } );
  },

  sourcesOf( text ) {
    return text.split( "\n" ).map( ( line ) => line.trim() ).filter( ( line ) => line );
  },

  async create() {
    const name = Dom.get( "batches-new-name" ).value.trim();
    if ( !name ) return;
    let detail;
    try {
      detail = await Api.post( "/api/batches" , {
        name: name,
        sources: this.sourcesOf( Dom.get( "batches-new-sources" ).value ),
        people_scope: Dom.get( "batches-new-scope" ).value,
      } );
    } catch ( error ) {
      this.fail( error );
      return;
    }
    Dom.get( "batches-new-form" ).reset();
    Dom.toast( I18n.get( "batches.created" ).replace( "{name}" , name ) , "ok" );
    this.go( detail.batch.id );
  },

  // --- one batch ------------------------------------------------------------

  async openBatch() {
    let detail;
    try {
      detail = await Api.request( this.path() );
    } catch ( error ) {
      this.fail( error );
      this.go( "" );
      return;
    }
    this.show( detail );
  },

  show( detail ) {
    this.detail = detail;
    const batch = detail.batch;
    document.title = batch.name + " · " + I18n.get( "app.title" );
    Dom.swap( Dom.get( "batch-name" ) , Dom.editable( batch.name , {
      label: I18n.get( "batches.name_label" ),
      maxLength: 80,
      save: async ( name ) => {
        await Api.post( this.path() , { name: name } );
        Dom.toast( I18n.get( "batches.saved" ) , "ok" );
        return true;
      },
    } ) );
    Dom.get( "batch-sources" ).value = batch.sources.join( "\n" );
    Dom.get( "batch-scope" ).value = batch.people_scope;
    Dom.text( Dom.get( "batch-summary" ) , I18n.get( "batches.counts" ).replace( "{images}" , batch.images ).replace( "{faces}" , batch.faces ) );
    const busy = this.busy( batch );
    Dom.show( Dom.get( "batch-progress-box" ) , busy );
    if ( busy ) {
      const percent = batch.total > 0 ? Math.round( 100 * batch.done / batch.total ) : 0;
      Dom.get( "batch-progress" ).style.width = percent + "%";
      Dom.get( "batch-progress" ).parentElement.setAttribute( "aria-valuenow" , String( percent ) );
      Dom.text( Dom.get( "batch-progress-text" ) , this.statusText( batch ) );
    }
    const error = Dom.get( "batch-error" );
    Dom.text( error , I18n.get( "batches.failed" ).replace( "{error}" , batch.error ) );
    Dom.show( error , batch.status === "failed" );
    Dom.get( "batch-scan" ).disabled = busy;
    Dom.show( Dom.get( "batch-people-empty" ) , !busy && detail.people.length === 0 );
    Dom.swap( Dom.get( "batch-people" ) , ...detail.people.map( ( person ) => this.tile( person ) ) );
    this.poll( batch );
  },

  // While it scans, ask after it every 2 seconds; when it is done the people
  // are drawn from the last answer.
  poll( batch ) {
    clearTimeout( this.again );
    if ( !this.busy( batch ) ) return;
    const id = batch.id;
    this.again = setTimeout( async () => {
      if ( this.batchId !== id || this.personId ) return;
      try {
        this.show( await Api.request( this.path( id ) ) );
      } catch ( error ) {
        this.fail( error );
      }
    } , 2000 );
  },

  tile( person ) {
    return Dom.el( "div" , { class: "person-tile-col" , children: [
      Dom.el( "a" , {
        class: "d-block text-center text-reset text-decoration-none person-tile",
        attrs: { href: "/batches#" + this.batchId + "/" + person.id },
        on: { click: ( event ) => { event.preventDefault(); this.go( this.batchId , person.id ); } },
        children: [
          person.cover ? People.face( person.cover ) : Dom.el( "div" , { class: "person-face" } ),
          Dom.el( "div" , {
            class: "small mt-1 text-truncate" + ( person.name ? " fw-semibold" : " text-body-secondary" ),
            text: person.name || I18n.get( "batches.unnamed" ),
          } ),
          Dom.el( "div" , { class: "small text-body-secondary" , text:
            I18n.get( "batches.person_counts" ).replace( "{faces}" , person.faces ).replace( "{images}" , person.images ) } ),
        ],
      } ),
    ] } );
  },

  async scan() {
    try {
      this.show( await Api.post( this.path() + "/scan" ) );
    } catch ( error ) {
      this.fail( error );
    }
  },

  async saveSources() {
    try {
      this.show( await Api.post( this.path() , { sources: this.sourcesOf( Dom.get( "batch-sources" ).value ) } ) );
      Dom.toast( I18n.get( "batches.saved" ) , "ok" );
    } catch ( error ) {
      this.fail( error );
    }
  },

  async changeScope( select ) {
    const scope = select.value;
    const before = this.detail.batch.people_scope;
    if ( scope === before ) return;
    if ( !await Dom.confirm( I18n.get( "batches.scope_confirm" ) ) ) {
      select.value = before;
      return;
    }
    try {
      this.show( await Api.post( this.path() , { people_scope: scope } ) );
    } catch ( error ) {
      select.value = before;
      this.fail( error );
    }
  },

  async remove() {
    if ( !await Dom.confirm( I18n.get( "batches.delete_confirm" ).replace( "{name}" , this.detail.batch.name ) ) ) return;
    try {
      await Api.post( this.path() + "/delete" );
    } catch ( error ) {
      this.fail( error );
      return;
    }
    Dom.toast( I18n.get( "batches.deleted" ) , "ok" );
    this.go( "" );
  },

  // --- one person -----------------------------------------------------------

  async openPerson() {
    let reply;
    try {
      reply = await Api.request( this.path() + "/people/" + encodeURIComponent( this.personId ) );
      this.accounts = ( await Api.request( "/api/people" ) ).people;
    } catch ( error ) {
      this.fail( error );
      this.go( this.batchId );
      return;
    }
    this.person = reply;
    const person = reply.person;
    const back = Dom.get( "batch-person-back" );
    back.setAttribute( "href" , "/batches#" + this.batchId );
    back.onclick = ( event ) => { event.preventDefault(); this.go( this.batchId ); };
    const cover = Dom.get( "batch-person-cover" );
    if ( person.cover ) cover.src = People.cropPath( person.cover );
    Dom.show( cover , Boolean( person.cover ) );
    Dom.swap( Dom.get( "batch-person-name" ) , Dom.editable( person.name , {
      label: I18n.get( "batches.name_label" ),
      placeholder: I18n.get( "batches.unnamed" ),
      maxLength: 80,
      optional: true,
      save: async ( name ) => {
        await Api.post( "/api/people/" + encodeURIComponent( person.id ) , { name: name } );
        this.person.person.name = name;
        Dom.toast( I18n.get( "batches.saved" ) , "ok" );
        return true;
      },
    } ) );
    Dom.text( Dom.get( "batch-person-count" ) , I18n.get( "batches.person_counts" ).replace( "{faces}" , person.faces ).replace( "{images}" , person.images ) );
    Dom.show( Dom.get( "batch-person-wide" ) , !person.account_wide );
    document.title = ( person.name || I18n.get( "batches.unnamed" ) ) + " · " + I18n.get( "app.title" );
    this.paintMerge();
    const slider = Dom.get( "batch-close" );
    slider.value = String( reply.match );
    this.paintImages();
    this.slide( Number( slider.value ) );
  },

  paintMerge() {
    const options = [ Dom.el( "option" , { text: I18n.get( "batches.merge_pick" ) , attrs: { value: "" } } ) ];
    this.accounts
      .filter( ( other ) => other.id !== this.personId )
      .forEach( ( other ) => options.push( Dom.el( "option" , {
        text: other.name || I18n.get( "batches.unnamed" ),
        attrs: { value: other.id },
      } ) ) );
    Dom.swap( Dom.get( "batch-person-merge" ) , ...options );
  },

  async makeWide() {
    try {
      await Api.post( "/api/people/" + encodeURIComponent( this.personId ) + "/account-wide" );
    } catch ( error ) {
      this.fail( error );
      return;
    }
    Dom.toast( I18n.get( "batches.made_wide" ) , "ok" );
    await this.openPerson();
  },

  // The one chosen is kept; this person is folded into it.
  async merge() {
    const keep = Dom.get( "batch-person-merge" ).value;
    if ( !keep ) return;
    try {
      await Api.post( "/api/people/" + encodeURIComponent( keep ) + "/merge" , { other_id: this.personId } );
    } catch ( error ) {
      this.fail( error );
      return;
    }
    Dom.toast( I18n.get( "batches.merged" ) , "ok" );
    this.go( this.batchId );
  },

  // --- picking photos -------------------------------------------------------

  paintImages() {
    this.boxes = new Map();
    const tiles = this.person.images.map( ( image ) => {
      const box = Dom.el( "input" , {
        class: "form-check-input",
        attrs: { type: "checkbox" , id: "batch-image-" + image.id , "aria-label": image.name },
        on: { change: () => this.tick( image.id , box.checked ) },
      } );
      this.boxes.set( image.id , box );
      return Dom.el( "div" , { class: "col" , children: [
        Dom.el( "div" , { class: "position-relative" , children: [
          Dom.el( "a" , {
            attrs: { href: "/api/batch-images/" + encodeURIComponent( image.id ) + "/full" , target: "_blank" , rel: "noopener" },
            children: [ Dom.el( "img" , {
              class: "img-fluid rounded w-100",
              attrs: { src: "/api/batch-images/" + encodeURIComponent( image.id ) + "/thumb" , alt: image.name , loading: "lazy" , decoding: "async" },
            } ) ],
          } ),
          Dom.el( "div" , { class: "position-absolute top-0 start-0 m-2 bg-body rounded p-1 lh-1" , children: [ box ] } ),
        ] } ),
        Dom.el( "div" , { class: "small text-truncate mt-1" , text: image.name , attrs: { title: image.path } } ),
        Dom.el( "div" , { class: "small text-body-secondary" , text: image.likeness.toFixed( 2 ) } ),
      ] } );
    } );
    Dom.swap( Dom.get( "batch-images" ) , ...tiles );
    Dom.show( Dom.get( "batch-images-empty" ) , tiles.length === 0 );
  },

  // Moving the slider ticks the grouped images and those at least this alike,
  // and unticks the rest. Ticking by hand afterwards still works.
  slide( value ) {
    Dom.text( Dom.get( "batch-close-value" ) , value.toFixed( 2 ) );
    this.picked = new Set( this.person.images
      .filter( ( image ) => image.grouped || image.likeness >= value )
      .map( ( image ) => image.id ) );
    this.boxes.forEach( ( box , id ) => { box.checked = this.picked.has( id ); } );
    this.count();
  },

  tick( id , on ) {
    if ( on ) this.picked.add( id );
    else this.picked.delete( id );
    this.count();
  },

  pickAll( on ) {
    this.picked = new Set( on ? this.person.images.map( ( image ) => image.id ) : [] );
    this.boxes.forEach( ( box , id ) => { box.checked = this.picked.has( id ); } );
    this.count();
  },

  count() {
    Dom.text( Dom.get( "batch-selected" ) , I18n.get( "batches.selected" )
      .replace( "{count}" , this.picked.size ).replace( "{total}" , this.person.images.length ) );
    this.lock( false );
  },

  // The actions need something ticked, and wait while one is under way.
  lock( working ) {
    this.working = working;
    const off = working || this.picked.size === 0;
    Dom.get( "batch-copy" ).disabled = off;
    Dom.get( "batch-zip" ).disabled = off;
  },

  ids() {
    // In the order shown, which is the order the server numbers them in.
    return this.person.images.filter( ( image ) => this.picked.has( image.id ) ).map( ( image ) => image.id );
  },

  async copy() {
    const folder = Dom.get( "batch-folder" ).value.trim();
    if ( !folder ) {
      App.showError( I18n.get( "batches.folder_needed" ) );
      return;
    }
    this.lock( true );
    try {
      const reply = await Api.post( this.path() + "/export" , { image_ids: this.ids() , folder: folder } );
      Dom.toast( I18n.get( "batches.copied" ).replace( "{count}" , reply.copied ).replace( "{folder}" , reply.folder ) , "ok" );
    } catch ( error ) {
      this.fail( error );
    } finally {
      this.lock( false );
    }
  },

  // The zip comes back as the response body, so it is fetched here rather
  // than through Api.request, which reads JSON.
  async zip() {
    // The same characters the server keeps in the zip's name.
    const name = ( this.person.person.name || "" ).replace( /[^\p{L}\p{N} _-]/gu , "" ).trim() || I18n.get( "batches.zip_name" );
    this.lock( true );
    try {
      const response = await fetch( this.path() + "/zip" , {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify( { image_ids: this.ids() , name: name , csrf_token: Api.csrfToken } ),
      } );
      if ( !response.ok ) {
        let payload = {};
        try { payload = await response.json(); } catch ( parseError ) { payload = {}; }
        throw new Error( Api.failureText( payload , response ) );
      }
      const url = URL.createObjectURL( await response.blob() );
      const link = Dom.el( "a" , { attrs: { href: url , download: name + ".zip" } } );
      document.body.appendChild( link );
      link.click();
      link.remove();
      setTimeout( () => URL.revokeObjectURL( url ) , 10000 );
    } catch ( error ) {
      this.fail( error );
    } finally {
      this.lock( false );
    }
  },
};
