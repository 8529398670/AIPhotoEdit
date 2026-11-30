// The "Edit with AI" card on a photo's page: pick a service and model, say
// what should change (or tap a saved idea), choose how many results, and go.
//
// The edit runs on the server as a job (app/models/edits.py). This page asks
// after each unfinished job every POLL_MS and shows a line for it: waiting,
// working (with how many results are in), then done or what went wrong. Each
// result is a version the moment it arrives, so the photo reloads as they
// come in, and the first one is shown. Leaving the page leaves the job
// running; coming back picks it up again.
//
// Photo (photo.js) owns the photo and calls shown() whenever the photo or the
// version being looked at changes: that version is what an edit starts from.
const PhotoEdit = {
  POLL_MS: 1500,
  storageKey: "photo-edit-choice",
  status: null,
  presetList: null,
  canShare: false,
  photoId: "",
  photo: null,
  parent: null,
  // This photo's jobs being shown, by id, and the line drawn for each.
  jobs: {},
  lines: {},
  timer: 0,
  turn: 0,
  // True from pressing Run until the server has the job.
  starting: false,

  init( me ) {
    this.me = me;
    if ( me.files_enabled === false ) return;
    Dom.get( "photo-ai-provider" ).addEventListener( "change" , () => { this.paintModels(); this.remember(); } );
    Dom.get( "photo-ai-model" ).addEventListener( "change" , () => { this.paintService(); this.remember(); } );
    Dom.get( "photo-ai-count" ).addEventListener( "change" , () => this.remember() );
    Dom.get( "photo-ai-prompt" ).addEventListener( "input" , () => this.paintChars() );
    Dom.onSubmit( Dom.get( "photo-ai-form" ) , ( event ) => this.onRun( event ) );
    Dom.onPress( Dom.get( "photo-ai-save-preset" ) , () => this.openPresetForm() );
    Dom.onPress( Dom.get( "photo-ai-preset-cancel" ) , () => Dom.show( Dom.get( "photo-ai-preset-form" ) , false ) );
    Dom.onPress( Dom.get( "photo-ai-preset-save" ) , () => this.savePreset() );
    Dom.get( "photo-ai-preset-label" ).addEventListener( "keydown" , ( event ) => {
      if ( event.key === "Enter" ) {
        event.preventDefault();
        Dom.get( "photo-ai-preset-save" ).click();
      }
    } );
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen !== "photo" ) this.stopPolling();
    } );
    // An undo now could take away the very version the edit is working
    // from, so undo and redo wait while one runs on the photo showing.
    Undo.blocker = () => Nav.current() === "photo" && this.busy();
    this.paintCount();
    this.paintChars();
  },

  // -- what the pickers offer ----------------------------------------------

  async refresh() {
    try {
      const [ status , presets ] = await Promise.all( [ Api.aiStatus() , Api.presets() ] );
      this.status = status;
      this.presetList = presets.presets;
      this.canShare = presets.can_share;
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    this.paintProviders();
    this.paintPresets();
    // The history names AI versions by model, which it now knows.
    if ( Photo.photo ) Photo.show( Photo.photo , Photo.selected );
  },

  chosen() {
    try {
      return JSON.parse( window.localStorage.getItem( this.storageKey ) || "{}" ) || {};
    } catch ( error ) {
      return {};
    }
  },

  // The model is remembered with what was newest then, so a newer one
  // arriving becomes the choice again (the server lists newest first).
  remember() {
    const service = this.service();
    window.localStorage.setItem( this.storageKey , JSON.stringify( {
      provider: Dom.get( "photo-ai-provider" ).value,
      model: Dom.get( "photo-ai-model" ).value,
      newest: service && service.models.length ? service.models[ 0 ].id : "",
      count: Dom.get( "photo-ai-count" ).value,
    } ) );
  },

  service() {
    const id = Dom.get( "photo-ai-provider" ).value;
    return this.status ? this.status.services.find( ( service ) => service.id === id ) : null;
  },

  model() {
    const service = this.service();
    const id = Dom.get( "photo-ai-model" ).value;
    return service ? service.models.find( ( model ) => model.id === id ) : null;
  },

  // "Nano Banana (fast)" for gemini-2.5-flash-image; the id when unknown.
  modelLabel( providerId , modelId ) {
    const service = this.status && this.status.services.find( ( each ) => each.id === providerId );
    const model = service && service.models.find( ( each ) => each.id === modelId );
    return model ? model.label : modelId;
  },

  serviceLabel( providerId ) {
    const service = this.status && this.status.services.find( ( each ) => each.id === providerId );
    return service ? service.label : providerId;
  },

  paintProviders() {
    const select = Dom.get( "photo-ai-provider" );
    const previous = select.value || this.chosen().provider;
    const services = this.status.services;
    Dom.swap( select , ...services.map( ( service ) => Dom.el( "option" , {
      attrs: { value: service.id },
      text: service.uses === "" ? I18n.get( "edit.option_not_set_up" ).replace( "{service}" , service.label ) : service.label,
    } ) ) );
    // The last one used, else the first that is ready to go.
    const ready = services.find( ( service ) => service.uses !== "" );
    const keep = services.find( ( service ) => service.id === previous );
    select.value = ( keep || ready || services[ 0 ] || {} ).id || "";
    this.paintModels();
  },

  paintModels() {
    const select = Dom.get( "photo-ai-model" );
    const service = this.service();
    const models = service ? service.models : [];
    // The newest is first and is the default; a person's own pick stays
    // only until a newer model arrives.
    const saved = this.chosen();
    const stillNewest = models.length && saved.newest === models[ 0 ].id;
    const previous = select.value || ( stillNewest ? saved.model : "" );
    Dom.swap( select , ...models.map( ( model , index ) => Dom.el( "option" , {
      attrs: { value: model.id },
      text: index === 0 && models.length > 1 ? I18n.get( "edit.newest_model" ).replace( "{model}" , () => model.label ) : model.label,
    } ) ) );
    select.value = models.some( ( model ) => model.id === previous ) ? previous : ( models.length ? models[ 0 ].id : "" );
    this.paintService();
  },

  // Where the photo goes, whose key pays, and what is left; and whether this
  // model takes a prompt at all (PhotoCraft's fixes do not).
  paintService() {
    const service = this.service();
    const model = this.model();
    const line = Dom.get( "photo-ai-service" );
    if ( !service ) {
      Dom.clear( line );
      return;
    }
    const parts = [];
    if ( model && model.description ) parts.push( model.description );
    parts.push( service.needs_key
      ? I18n.get( "edit.sends_to" ).replace( "{who}" , service.sends_to )
      : I18n.get( "edit.sends_nowhere" ) );
    const allowance = this.status.allowance;
    if ( service.uses === "own" ) parts.push( I18n.get( "edit.uses_own" ) );
    if ( service.uses === "server" ) {
      parts.push( allowance.limit === null
        ? I18n.get( "edit.uses_server_unlimited" )
        : I18n.get( "edit.uses_server" ).replace( "{left}" , allowance.left ).replace( "{limit}" , allowance.limit ) );
    }
    const children = [ document.createTextNode( parts.join( " " ) ) ];
    if ( service.uses === "" ) {
      children.push( document.createTextNode( " " ) );
      children.push( Dom.el( "span" , { class: "text-danger" , text: I18n.get( "edit.not_set_up" ).replace( "{service}" , service.label ) + " " } ) );
      children.push( Dom.el( "a" , { attrs: { href: "/ai" } , text: I18n.get( "edit.set_up_link" ) } ) );
    }
    Dom.swap( line , ...children );
    const prompted = !model || model.prompt;
    Dom.show( Dom.get( "photo-ai-prompt-row" ) , prompted );
    Dom.show( Dom.get( "photo-ai-presets-row" ) , prompted && !PhotoInsert.on );
    Dom.get( "photo-ai-run" ).disabled = service.uses === "";
  },

  paintCount() {
    const select = Dom.get( "photo-ai-count" );
    Dom.swap( select , ...[ 1 , 2 , 3 , 4 ].map( ( count ) => Dom.el( "option" , {
      attrs: { value: String( count ) },
      text: count === 1 ? I18n.get( "edit.count_one" ) : I18n.get( "edit.count_many" ).replace( "{count}" , count ),
    } ) ) );
    select.value = String( this.chosen().count || 1 );
    if ( !select.value ) select.value = "1";
  },

  paintChars() {
    const box = Dom.get( "photo-ai-prompt" );
    if ( box.value.trim() ) Dom.clearFieldError( box );
    const length = box.value.length;
    Dom.text( Dom.get( "photo-ai-chars" ) , length > 1500 ? I18n.get( "edit.chars" ).replace( "{count}" , length ) : "" );
  },

  // -- presets ---------------------------------------------------------------

  // One button per preset: a tap fills the prompt. Your own (and, for the
  // owner, the shared ones) carry a small remove button.
  paintPresets() {
    const holder = Dom.get( "photo-ai-presets" );
    const list = this.presetList || [];
    if ( !list.length ) {
      Dom.swap( holder , Dom.el( "span" , { class: "small text-body-secondary" , text: I18n.get( "edit.presets_empty" ) } ) );
      return;
    }
    Dom.swap( holder , ...list.map( ( preset ) => {
      const removable = !preset.shared || this.canShare;
      const use = Dom.el( "button" , {
        class: "btn btn-sm " + ( preset.shared ? "btn-outline-primary" : "btn-outline-secondary" ),
        attrs: { type: "button" , title: preset.prompt },
        text: preset.label,
        on: { click: () => this.usePreset( preset ) },
      } );
      if ( !removable ) return Dom.el( "span" , { attrs: { "data-key": preset.id } , children: [ use ] } );
      const remove = Dom.el( "button" , {
        class: "btn btn-sm " + ( preset.shared ? "btn-outline-primary" : "btn-outline-secondary" ),
        attrs: { type: "button" , "aria-label": I18n.get( "edit.remove_preset" ).replace( "{label}" , preset.label ) },
        children: [ Dom.el( "i" , { class: "bi bi-x" , attrs: { "aria-hidden": "true" } } ) ],
        on: { click: () => this.deletePreset( preset ) },
      } );
      return Dom.el( "span" , { class: "btn-group" , attrs: { role: "group" , "data-key": preset.id } , children: [ use , remove ] } );
    } ) );
  },

  usePreset( preset ) {
    const prompt = Dom.get( "photo-ai-prompt" );
    prompt.value = preset.prompt;
    prompt.dataset.preset = preset.id;
    this.paintChars();
    prompt.focus();
  },

  openPresetForm() {
    const prompt = Dom.get( "photo-ai-prompt" ).value.trim();
    if ( !prompt ) {
      Dom.fieldError( Dom.get( "photo-ai-prompt" ) , I18n.get( "edit.preset_needs_prompt" ) );
      return;
    }
    Dom.clearFieldError( Dom.get( "photo-ai-prompt" ) );
    Dom.show( Dom.get( "photo-ai-preset-share-wrap" ) , this.canShare );
    Dom.get( "photo-ai-preset-share" ).checked = false;
    Dom.show( Dom.get( "photo-ai-preset-form" ) , true );
    Dom.get( "photo-ai-preset-label" ).focus();
  },

  async savePreset() {
    const input = Dom.get( "photo-ai-preset-label" );
    const label = input.value.trim();
    const prompt = Dom.get( "photo-ai-prompt" ).value.trim();
    const shared = this.canShare && Dom.get( "photo-ai-preset-share" ).checked;
    if ( !label ) {
      input.focus();
      return;
    }
    let reply;
    try {
      reply = await Api.createPreset( label , prompt , shared );
    } catch ( error ) {
      Dom.fieldError( input , error.message );
      return;
    }
    Dom.clearFieldError( input );
    input.value = "";
    Dom.show( Dom.get( "photo-ai-preset-form" ) , false );
    const before = new Set( ( this.presetList || [] ).map( ( preset ) => preset.id ) );
    this.presetList = reply.presets;
    this.paintPresets();
    const made = reply.presets.find( ( preset ) => !before.has( preset.id ) );
    if ( !made ) return;
    Undo.record( {
      label: I18n.get( "undo.preset_added" ).replace( "{label}" , label ),
      screen: null,
      undo: async () => this.showPresets( await Api.deletePreset( made.id , shared ) ),
      redo: async () => this.showPresets( await Api.restorePreset( made.id , shared ) ),
    } );
  },

  async deletePreset( preset ) {
    let reply;
    try {
      reply = await Api.deletePreset( preset.id , preset.shared );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    this.showPresets( reply );
    Undo.record( {
      label: I18n.get( "undo.preset_deleted" ).replace( "{label}" , preset.label ),
      toast: true,
      screen: null,
      undo: async () => this.showPresets( await Api.restorePreset( preset.id , preset.shared ) ),
      redo: async () => this.showPresets( await Api.deletePreset( preset.id , preset.shared ) ),
    } );
  },

  showPresets( reply ) {
    this.presetList = reply.presets;
    this.canShare = reply.can_share;
    this.paintPresets();
  },

  // -- which photo, which version ----------------------------------------------

  // From Photo, each time the photo or the version on show changes.
  shown( photo , version , label ) {
    this.photo = photo;
    this.parent = version;
    Dom.text( Dom.get( "photo-ai-from" ) , I18n.get( "edit.from_version" ).replace( "{label}" , label ) );
    if ( photo.id !== this.photoId ) {
      this.photoId = photo.id;
      this.jobs = {};
      this.lines = {};
      Dom.clear( Dom.get( "photo-ai-jobs" ) );
      this.paintBusy();
      this.pickUp( photo.id );
    }
    if ( !this.status ) this.refresh();
  },

  // Edits still running on this photo from an earlier visit.
  async pickUp( photoId ) {
    let reply;
    try {
      reply = await Api.photoEdits( photoId );
    } catch ( error ) {
      return;
    }
    if ( photoId !== this.photoId ) return;
    reply.edits.filter( ( job ) => job.state === "queued" || job.state === "running" ).reverse().forEach( ( job ) => this.track( job , false ) );
    this.poll();
  },

  // -- running an edit ---------------------------------------------------------

  async onRun( event ) {
    event.preventDefault();
    if ( PhotoInsert.on ) return;
    const service = this.service();
    const model = this.model();
    if ( !service || !model || !this.parent ) return;
    const promptBox = Dom.get( "photo-ai-prompt" );
    const prompt = model.prompt ? promptBox.value.trim() : "";
    if ( model.prompt && !prompt ) {
      Dom.fieldError( promptBox , I18n.get( "edit.need_prompt" ) );
      promptBox.focus();
      return;
    }
    Dom.clearFieldError( promptBox );
    const preset = this.presetList && this.presetList.find( ( each ) => each.id === promptBox.dataset.preset && each.prompt === prompt );
    await this.start( {
      version_id: this.parent.id,
      provider: service.id,
      model: model.id,
      prompt: prompt,
      count: Number( Dom.get( "photo-ai-count" ).value ) || 1,
      preset_id: preset ? preset.id : "",
    } );
  },

  // "More like this" on an AI version: the same prompt, service and model,
  // from the same starting version, so the new results join it side by side.
  async moreLikeThis( version ) {
    if ( !version.ai || !version.parent ) return;
    await this.start( {
      version_id: version.parent,
      provider: version.ai.provider,
      model: version.ai.model,
      prompt: version.ai.prompt,
      count: Number( Dom.get( "photo-ai-count" ).value ) || 1,
      preset_id: version.ai.preset_id || "",
      mode: version.ai.mode || "",
      inputs: version.ai.inputs || [],
      box: version.ai.box || null,
      person_id: version.ai.person_id || "",
    } );
  },

  async start( fields ) {
    if ( this.busy() ) return;
    const photoId = this.photoId;
    let job;
    this.starting = true;
    this.paintBusy();
    try {
      job = await Api.startEdit( photoId , fields );
    } catch ( error ) {
      App.showError( error.message );
      return;
    } finally {
      this.starting = false;
      this.paintBusy();
    }
    if ( photoId !== this.photoId ) return;
    this.track( job , true );
    this.poll();
  },

  // A line for a job, newest at the top.
  track( job , fresh ) {
    this.jobs[ job.id ] = job;
    if ( this.lines[ job.id ] ) {
      this.paintLine( job );
      this.paintBusy();
      return;
    }
    const text = Dom.el( "span" , { class: "flex-grow-1 small text-break" } );
    const spinner = Dom.el( "span" , { class: "spinner-border spinner-border-sm flex-shrink-0" , attrs: { "aria-hidden": "true" } } );
    const stop = Dom.el( "button" , {
      class: "btn btn-sm btn-outline-secondary flex-shrink-0",
      attrs: { type: "button" },
      text: I18n.get( "edit.stop" ),
      on: { click: () => this.cancel( job.id ) },
    } );
    const dismiss = Dom.el( "button" , {
      class: "btn-close flex-shrink-0",
      attrs: { type: "button" , "aria-label": I18n.get( "edit.dismiss" ) },
      on: { click: () => this.dismiss( job.id ) },
    } );
    const box = Dom.el( "div" , {
      class: "alert d-flex align-items-center gap-2 mb-0 py-2",
      attrs: { role: "status" , "data-key": job.id },
      children: [ spinner , text , stop , dismiss ],
    } );
    this.lines[ job.id ] = { box , text , spinner , stop , dismiss , fresh , seen: job.made.length };
    Dom.get( "photo-ai-jobs" ).prepend( box );
    this.paintLine( job );
    this.paintBusy();
  },

  seconds( job ) {
    const from = new Date( job.started_at || job.created_at ).getTime();
    return Math.max( 0 , Math.round( ( Date.now() - from ) / 1000 ) );
  },

  paintLine( job ) {
    const line = this.lines[ job.id ];
    if ( !line ) return;
    const unfinished = job.state === "queued" || job.state === "running";
    let message;
    let tone = "secondary";
    if ( job.state === "queued" ) message = I18n.get( "edit.queued" );
    else if ( job.state === "running" && job.stopping ) message = I18n.get( "edit.stopping" );
    else if ( job.state === "running" ) {
      message = ( job.made.length ? I18n.get( "edit.running_some" ) : I18n.get( "edit.running" ) )
        .replace( "{made}" , job.made.length ).replace( "{count}" , job.count ).replace( "{seconds}" , this.seconds( job ) );
      tone = "primary";
    } else if ( job.state === "done" ) {
      message = I18n.get( "edit.done" ).replace( "{made}" , job.made.length ).replace( "{count}" , job.count );
      if ( job.failures.length ) message += " " + I18n.get( "edit.also_failed" ).replace( "{failures}" , job.failures.join( "; " ) );
      tone = job.failures.length ? "warning" : "success";
    } else if ( job.state === "failed" ) {
      message = ( job.error_kind === "refused" ? I18n.get( "edit.failed_refused" ) : I18n.get( "edit.failed" ) )
        .replace( "{service}" , this.serviceLabel( job.provider ) ).replace( "{error}" , job.error );
      tone = "danger";
    } else {
      message = I18n.get( "edit.cancelled" );
    }
    const what = this.modelLabel( job.provider , job.model ) + ( job.prompt ? " · " + this.clip( job.prompt , 80 ) : "" );
    Dom.swap( line.text ,
      Dom.el( "span" , { class: "d-block" , text: message } ),
      Dom.el( "span" , { class: "d-block text-body-secondary" , text: what } ),
    );
    line.box.className = "alert alert-" + tone + " d-flex align-items-center gap-2 mb-0 py-2";
    Dom.show( line.spinner , unfinished );
    Dom.show( line.stop , unfinished && !job.stopping );
    Dom.show( line.dismiss , !unfinished );
  },

  clip( text , length ) {
    return text.length > length ? text.slice( 0 , length - 1 ) + "…" : text;
  },

  dismiss( jobId ) {
    const line = this.lines[ jobId ];
    if ( line ) line.box.remove();
    delete this.lines[ jobId ];
    delete this.jobs[ jobId ];
    this.paintBusy();
  },

  async cancel( jobId ) {
    try {
      this.track( await Api.cancelEdit( jobId ) , false );
    } catch ( error ) {
      App.showError( error.message );
    }
  },

  // -- following the jobs --------------------------------------------------------

  unfinished() {
    return Object.values( this.jobs ).filter( ( job ) => job.state === "queued" || job.state === "running" );
  },

  // An edit on its way or running on this photo: until it ends, nothing that
  // would change the photo can be done (each job's Stop still works).
  busy() {
    return this.starting || this.unfinished().length > 0;
  },

  paintBusy() {
    const busy = this.busy();
    const panel = Dom.get( "photo-panel" );
    if ( panel.classList.contains( "ai-busy" ) === busy ) return;
    panel.classList.toggle( "ai-busy" , busy );
    panel.setAttribute( "aria-busy" , busy ? "true" : "false" );
    Dom.show( Dom.get( "photo-busy" ) , busy );
    [ "photo-ai-form" , "photo-results" , "photo-tree" ].forEach( ( id ) => { Dom.get( id ).inert = busy; } );
    [ "photo-adjust-button" , "photo-more" , "photo-blend" , "photo-delete-version" , "photo-delete" ].forEach( ( id ) => { Dom.get( id ).disabled = busy; } );
    Undo.changed();
  },

  stopPolling() {
    window.clearTimeout( this.timer );
    this.timer = 0;
  },

  poll() {
    this.stopPolling();
    if ( !this.unfinished().length ) return;
    this.timer = window.setTimeout( () => this.tick() , this.POLL_MS );
  },

  async tick() {
    this.timer = 0;
    const photoId = this.photoId;
    const turn = ++this.turn;
    const replies = await Promise.all( this.unfinished().map( ( job ) => Api.edit( job.id ).catch( () => job ) ) );
    if ( photoId !== this.photoId || turn !== this.turn ) return;
    let grew = null;
    const finished = [];
    replies.forEach( ( job ) => {
      const line = this.lines[ job.id ];
      if ( line && job.made.length > line.seen ) {
        // The first result of an edit is the one to look at.
        if ( line.seen === 0 ) grew = job.made[ 0 ];
        else if ( grew === null ) grew = "";
        line.seen = job.made.length;
      }
      if ( job.state !== "queued" && job.state !== "running" ) finished.push( job );
      this.track( job , false );
    } );
    if ( grew !== null ) await Photo.reloadIf( photoId , grew || undefined );
    if ( finished.length ) {
      finished.forEach( ( job ) => this.finished( job ) );
      this.refreshAllowance();
    }
    this.poll();
  },

  // An edit that made something is one undo step: undo takes its results
  // away (for the usual few minutes), redo puts them back.
  finished( job ) {
    if ( !job.made.length || !this.lines[ job.id ] || !this.lines[ job.id ].fresh ) return;
    const photoId = job.photo_id;
    const parent = job.parent_id;
    Undo.record( {
      label: I18n.get( "undo.ai_edit" ),
      screen: null,
      undo: async () => {
        let photo = null;
        for ( const id of job.made ) photo = await Api.deleteVersion( photoId , id ).catch( () => photo );
        if ( photo ) Photo.showIf( photo , parent );
      },
      redo: async () => {
        let photo = null;
        for ( const id of job.made ) photo = await Api.restoreVersion( photoId , id ).catch( () => photo );
        if ( photo ) Photo.showIf( photo , job.made[ 0 ] );
      },
    } );
  },

  async refreshAllowance() {
    try {
      this.status = await Api.aiStatus();
    } catch ( error ) {
      return;
    }
    this.paintService();
  },
};
