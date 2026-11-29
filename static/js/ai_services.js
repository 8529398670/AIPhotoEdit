// The AI services screen (/ai), for everyone: each service an edit can use,
// who receives the photo, whose key your edits would use, and your own keys.
// Also how many edits on the shared keys are left this month.
//
// A key goes to the server once, is checked with the service there, and never
// comes back: the page only ever sees its last four characters.
const AiServices = {
  status: null,

  async init( me ) {
    this.me = me;
    Dom.show( Dom.get( "ai-panel" ) , true );
    Dom.onSubmit( Dom.get( "ai-own-key-form" ) , ( event ) => this.onSave( event ) );
    Dom.get( "ai-own-provider" ).addEventListener( "change" , () => this.paintKeyLink() );
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen === "ai" ) this.refresh();
    } );
    await this.refresh();
  },

  async refresh() {
    try {
      this.show( await Api.aiStatus() );
    } catch ( error ) {
      App.showError( error.message );
    }
  },

  show( status ) {
    this.status = status;
    this.paintAllowance( status.allowance );
    this.paintTable( status.services );
    this.paintPicker( status.services );
  },

  paintAllowance( allowance ) {
    const meter = Dom.get( "ai-allowance-meter" );
    if ( allowance.limit === null ) {
      Dom.text( Dom.get( "ai-allowance-text" ) , I18n.get( "ai.allowance_unlimited" ).replace( "{used}" , allowance.used ) );
      Dom.show( meter , false );
      return;
    }
    const key = allowance.limit === 0 ? "ai.allowance_none" : "ai.allowance_left";
    Dom.text( Dom.get( "ai-allowance-text" ) , I18n.get( key )
      .replace( "{left}" , allowance.left )
      .replace( "{limit}" , allowance.limit )
      .replace( "{used}" , allowance.used ) );
    Dom.show( meter , allowance.limit > 0 );
    meter.setAttribute( "aria-valuemax" , String( allowance.limit ) );
    meter.setAttribute( "aria-valuenow" , String( allowance.used ) );
    const bar = Dom.get( "ai-allowance-bar" );
    bar.style.width = Math.min( 100 , allowance.limit ? allowance.used * 100 / allowance.limit : 0 ) + "%";
    bar.classList.toggle( "bg-warning" , allowance.left > 0 && allowance.left <= Math.max( 1 , allowance.limit / 5 ) );
    bar.classList.toggle( "bg-danger" , allowance.left === 0 );
  },

  // What an edit on this service would use, as a badge.
  uses( service ) {
    if ( service.uses === "own" ) return Dom.badge( I18n.get( "ai.uses_own" ).replace( "{hint}" , service.own_key.hint ) , "success" );
    if ( service.uses === "server" ) return Dom.badge( I18n.get( "ai.uses_shared" ) , "primary" );
    if ( service.uses === "none" ) return Dom.badge( I18n.get( "ai.uses_none" ) , "success" );
    return Dom.badge( I18n.get( "ai.uses_missing" ) , "secondary" );
  },

  paintTable( services ) {
    const rows = services.map( ( service ) => {
      const remove = service.own_key ? Dom.el( "button" , {
        class: "btn btn-sm btn-outline-danger",
        text: I18n.get( "ai.remove_key" ),
        attrs: { type: "button" , "data-write": "" },
        on: { click: () => this.remove( service ) },
      } ) : null;
      const unchecked = service.own_key && !service.own_key.checked
        ? Dom.el( "div" , { class: "small text-body-secondary" , text: AiServices.noteOf( service.own_key ) } )
        : null;
      return Dom.el( "tr" , { children: [
        Dom.el( "td" , { children: [
          Dom.el( "div" , { class: "fw-semibold" , text: service.label } ),
          Dom.el( "div" , { class: "small text-body-secondary" , text: service.models.map( ( model ) => model.label ).join( ", " ) } ),
        ] } ),
        Dom.el( "td" , { text: service.sends_to } ),
        Dom.el( "td" , { children: [ this.uses( service ) , unchecked ].filter( Boolean ) } ),
        Dom.el( "td" , { children: [ Dom.rowActions( service.label , [ remove ] ) ] } ),
      ] } );
    } );
    Dom.swap( Dom.get( "ai-services-table" ).querySelector( "tbody" ) , ...rows );
  },

  // Only the services that take a key; the choice survives a refresh.
  paintPicker( services ) {
    const select = Dom.get( "ai-own-provider" );
    const chosen = select.value;
    const options = services.filter( ( service ) => service.needs_key ).map( ( service ) => Dom.el( "option" , { text: service.label , attrs: { value: service.id } } ) );
    Dom.swap( select , ...options );
    if ( options.some( ( option ) => option.value === chosen ) ) select.value = chosen;
    this.paintKeyLink();
  },

  // Why a saved key isn't proven yet: the service's words, or the general line.
  noteOf( key ) {
    return key.note ? I18n.get( "ai.unchecked_because" ).replace( "{reason}" , key.note ) : I18n.get( "ai.unchecked" );
  },

  service( id ) {
    return ( this.status ? this.status.services : [] ).find( ( service ) => service.id === id );
  },

  paintKeyLink() {
    AiServices.keyLink( Dom.get( "ai-own-key-url" ) , this.service( Dom.get( "ai-own-provider" ).value ) );
  },

  // "Get a key from Google Gemini", pointing at that service's key page.
  keyLink( link , service ) {
    Dom.show( link , Boolean( service && service.key_url ) );
    if ( !service || !service.key_url ) return;
    link.href = service.key_url;
    Dom.text( link , I18n.get( "ai.get_key" ).replace( "{service}" , service.label ) );
  },

  async onSave( event ) {
    event.preventDefault();
    const input = Dom.get( "ai-own-key" );
    const provider = Dom.get( "ai-own-provider" ).value;
    const service = this.service( provider );
    try {
      this.show( await Api.setOwnAiKey( provider , input.value.trim() ) );
    } catch ( error ) {
      Dom.fieldError( input , error.message );
      return;
    }
    input.value = "";
    Dom.clearFieldError( input );
    const saved = this.service( provider );
    AiServices.savedToast( saved ? saved.own_key : null , service ? service.label : provider );
  },

  // Saved and proven, or saved with what stands in the way (a locked account).
  savedToast( key , label ) {
    if ( key && !key.checked && key.note ) {
      Dom.toast( I18n.get( "ai.key_saved_note" ).replace( "{service}" , label ).replace( "{reason}" , key.note ) , "ok" );
      return;
    }
    Dom.toast( I18n.get( key && key.checked ? "ai.key_saved" : "ai.key_saved_unchecked" ).replace( "{service}" , label ) , "ok" );
  },

  // Removing can be undone for a few minutes; the key itself never leaves the
  // server, so undo asks the server to put it back.
  async remove( service ) {
    try {
      this.show( await Api.deleteOwnAiKey( service.id ) );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    Undo.record( {
      label: I18n.get( "undo.ai_key_removed" ).replace( "{service}" , service.label ),
      toast: true,
      undo: async () => { this.show( await Api.restoreOwnAiKey( service.id ) ); },
      redo: async () => { this.show( await Api.deleteOwnAiKey( service.id ) ); },
    } );
  },
};
