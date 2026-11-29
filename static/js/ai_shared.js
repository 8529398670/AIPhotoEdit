// The Shared AI keys screen (/admin/ai), owner only: the keys everyone may
// use, and how many edits a month each person gets on them. app.js calls
// AiShared.init( me ) for admins; only the owner gets past the first line, and
// the server answers anyone else with a 404 regardless.
//
// Names are other people's text, so they go through textContent (Dom.el).
const AiShared = {
  view: null,

  async init( me ) {
    if ( !me.is_owner ) return;
    Dom.show( Dom.get( "ai-shared-panel" ) , true );
    Dom.onSubmit( Dom.get( "ai-shared-key-form" ) , ( event ) => this.onSaveKey( event ) );
    Dom.onSubmit( Dom.get( "ai-default-form" ) , ( event ) => this.onSaveDefault( event ) );
    Dom.get( "ai-shared-provider" ).addEventListener( "change" , () => this.paintKeyLink() );
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen === "ai-shared" ) this.refresh();
    } );
    await this.refresh();
  },

  async refresh() {
    try {
      this.show( await Api.aiOwner() );
    } catch ( error ) {
      App.showError( error.message );
    }
  },

  show( view ) {
    this.view = view;
    this.paintKeys( view.keys );
    this.paintPicker( view.keys );
    const input = Dom.get( "ai-default-monthly" );
    if ( document.activeElement !== input ) input.value = String( view.default_monthly );
    this.paintPeople( view );
  },

  paintKeys( keys ) {
    const rows = keys.map( ( row ) => {
      const remove = row.key ? Dom.el( "button" , {
        class: "btn btn-sm btn-outline-danger",
        text: I18n.get( "ai_shared.remove_key" ),
        attrs: { type: "button" },
        on: { click: () => this.removeKey( row ) },
      } ) : null;
      const state = row.key
        ? Dom.el( "span" , { children: [
          Dom.badge( I18n.get( "ai_shared.key_set" ).replace( "{hint}" , row.key.hint ) , "success" ),
          row.key.checked ? null : Dom.el( "div" , { class: "small text-body-secondary" , text: I18n.get( "ai.unchecked" ) } ),
        ].filter( Boolean ) } )
        : Dom.badge( I18n.get( "ai_shared.key_missing" ) , "secondary" );
      return Dom.el( "tr" , { children: [
        Dom.el( "td" , { class: "fw-semibold" , text: row.label } ),
        Dom.el( "td" , { children: [ state ] } ),
        Dom.el( "td" , { children: [ Dom.rowActions( row.label , [ remove ] ) ] } ),
      ] } );
    } );
    Dom.swap( Dom.get( "ai-shared-keys-table" ).querySelector( "tbody" ) , ...rows );
  },

  paintPicker( keys ) {
    const select = Dom.get( "ai-shared-provider" );
    const chosen = select.value;
    Dom.swap( select , ...keys.map( ( row ) => Dom.el( "option" , { text: row.label , attrs: { value: row.provider } } ) ) );
    if ( keys.some( ( row ) => row.provider === chosen ) ) select.value = chosen;
    this.paintKeyLink();
  },

  paintKeyLink() {
    const provider = Dom.get( "ai-shared-provider" ).value;
    const row = ( this.view ? this.view.keys : [] ).find( ( each ) => each.provider === provider );
    AiServices.keyLink( Dom.get( "ai-shared-key-url" ) , row ? { label: row.label , key_url: row.key_url } : null );
  },

  // One row per person: what they used this month, and their number, which
  // saves when it changes. Blank follows the default. The owner's own row
  // says "No limit" instead of a box.
  paintPeople( view ) {
    const rows = view.people.map( ( person ) => {
      let allowance;
      if ( person.limit === null ) {
        allowance = Dom.el( "span" , { class: "text-body-secondary" , text: I18n.get( "ai_shared.no_limit" ) } );
      } else {
        const id = "ai-monthly-" + person.user_id;
        const input = Dom.el( "input" , {
          class: "form-control form-control-sm ai-monthly-input",
          attrs: {
            id: id, type: "number", min: "0", max: "100000", step: "1",
            placeholder: I18n.get( "ai_shared.default_placeholder" ).replace( "{count}" , view.default_monthly ),
            "aria-label": I18n.get( "ai_shared.monthly_label" ).replace( "{name}" , person.display_name ),
            value: person.monthly === null ? "" : String( person.monthly ),
          },
        } );
        input.addEventListener( "change" , () => this.setMonthly( person , input ) );
        allowance = input;
      }
      const used = person.limit === null || person.limit === undefined
        ? String( person.used )
        : I18n.get( "ai_shared.used_of" ).replace( "{used}" , person.used ).replace( "{limit}" , person.limit );
      return Dom.el( "tr" , { children: [
        Dom.el( "td" , { children: [
          Dom.el( "div" , { class: "fw-semibold" , text: person.display_name } ),
          person.disabled ? Dom.badge( I18n.get( "ai_shared.disabled" ) , "secondary" ) : null,
        ].filter( Boolean ) } ),
        Dom.el( "td" , { text: used } ),
        Dom.el( "td" , { children: [ allowance ] } ),
        Dom.el( "td" , { class: "small" , text: person.own_keys.length ? person.own_keys.map( ( id ) => this.label( id ) ).join( ", " ) : "—" } ),
      ] } );
    } );
    Dom.swap( Dom.get( "ai-people-table" ).querySelector( "tbody" ) , ...rows );
  },

  label( provider ) {
    const row = ( this.view ? this.view.keys : [] ).find( ( each ) => each.provider === provider );
    return row ? row.label : provider;
  },

  async setMonthly( person , input ) {
    const raw = input.value.trim();
    const monthly = raw === "" ? null : Number( raw );
    if ( monthly !== null && ( !Number.isInteger( monthly ) || monthly < 0 ) ) {
      Dom.fieldError( input , I18n.get( "ai_shared.bad_number" ) );
      return;
    }
    const before = person.monthly;
    try {
      this.show( await Api.setAiAllowance( person.user_id , monthly ) );
    } catch ( error ) {
      Dom.fieldError( input , error.message );
      return;
    }
    Undo.record( {
      label: I18n.get( "undo.ai_allowance" ).replace( "{name}" , person.display_name ),
      undo: async () => { this.show( await Api.setAiAllowance( person.user_id , before ) ); },
      redo: async () => { this.show( await Api.setAiAllowance( person.user_id , monthly ) ); },
    } );
    Dom.toast( I18n.get( "ai_shared.saved" ) , "ok" );
  },

  async onSaveDefault( event ) {
    event.preventDefault();
    const input = Dom.get( "ai-default-monthly" );
    const monthly = Number( input.value );
    const before = this.view.default_monthly;
    try {
      this.show( await Api.setAiDefault( monthly ) );
    } catch ( error ) {
      Dom.fieldError( input , error.message );
      return;
    }
    Dom.clearFieldError( input );
    Undo.record( {
      label: I18n.get( "undo.ai_default" ),
      undo: async () => { this.show( await Api.setAiDefault( before ) ); },
      redo: async () => { this.show( await Api.setAiDefault( monthly ) ); },
    } );
    Dom.toast( I18n.get( "ai_shared.saved" ) , "ok" );
  },

  async onSaveKey( event ) {
    event.preventDefault();
    const input = Dom.get( "ai-shared-key" );
    const provider = Dom.get( "ai-shared-provider" ).value;
    try {
      this.show( await Api.setSharedAiKey( provider , input.value.trim() ) );
    } catch ( error ) {
      Dom.fieldError( input , error.message );
      return;
    }
    input.value = "";
    Dom.clearFieldError( input );
    const row = this.view.keys.find( ( each ) => each.provider === provider );
    Dom.toast( I18n.get( row && row.key && row.key.checked ? "ai.key_saved" : "ai.key_saved_unchecked" ).replace( "{service}" , this.label( provider ) ) , "ok" );
  },

  async removeKey( row ) {
    try {
      this.show( await Api.deleteSharedAiKey( row.provider ) );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    Undo.record( {
      label: I18n.get( "undo.ai_key_removed" ).replace( "{service}" , row.label ),
      toast: true,
      undo: async () => { this.show( await Api.restoreSharedAiKey( row.provider ) ); },
      redo: async () => { this.show( await Api.deleteSharedAiKey( row.provider ) ); },
    } );
  },
};
