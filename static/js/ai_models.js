// The Models card on the Shared AI keys screen (/admin/ai), owner only: which
// models each AI service offers in everyone's picker. It looks after itself
// (app/models/ai_models.py: a daily check takes on the newest models that
// pass a test edit and switches off retired ones); this card shows that, runs
// the check now, and lets the owner make exceptions that stick.
//
// Names and descriptions come from the services, so they go through
// textContent (Dom.el).
const AiModels = {
  view: null,
  open: new Set(),
  filters: {},
  // How many of a refresh's new models show before the filter is needed.
  SHOWN: 12,

  async init( me ) {
    if ( !me.is_owner ) return;
    window.addEventListener( "nav" , ( event ) => {
      if ( event.detail.screen === "ai-shared" ) this.load();
    } );
    await this.load();
  },

  async load() {
    try {
      this.show( await Api.aiModels() );
    } catch ( error ) {
      App.showError( error.message );
    }
  },

  show( view ) {
    this.view = view;
    Dom.swap( Dom.get( "ai-models-list" ) , ...view.services.map( ( service ) => this.item( service ) ) );
  },

  text( key , values ) {
    let text = I18n.get( "ai_models." + key );
    Object.entries( values || {} ).forEach( ( [ name , value ] ) => {
      text = text.replace( "{" + name + "}" , () => String( value ) );
    } );
    return text;
  },

  // One accordion item per service. Its header says at a glance how many
  // models are on, and how many the last refresh found that are new.
  item( service ) {
    const id = "ai-models-" + service.provider;
    const shown = this.open.has( service.provider );
    const on = service.models.filter( ( model ) => model.on ).length;
    const retiring = service.models.filter( ( model ) => model.on && ( model.retires || model.listed === false ) ).length;
    const header = Dom.el( "button" , {
      class: "accordion-button" + ( shown ? "" : " collapsed" ),
      attrs: { type: "button" , "data-bs-toggle": "collapse" , "data-bs-target": "#" + id , "aria-expanded": String( shown ) , "aria-controls": id },
      children: [
        Dom.el( "span" , { class: "fw-semibold me-2" , text: service.label } ),
        Dom.el( "span" , { class: "d-flex flex-wrap gap-1" , children: [
          Dom.badge( this.text( "count_on" , { count: on } ) , "secondary" ),
          service.new.length ? Dom.badge( this.text( "count_new" , { count: service.new.length } ) , "primary" ) : null,
          retiring ? Dom.badge( this.text( "count_retiring" , { count: retiring } ) , "warning" ) : null,
        ].filter( Boolean ) } ),
      ],
    } );
    const body = Dom.el( "div" , { class: "accordion-body" , children: [
      this.toolbar( service ),
      this.table( service ),
      service.can_refresh ? this.found( service ) : null,
      service.can_refresh ? this.byName( service ) : null,
    ].filter( Boolean ) } );
    const collapse = Dom.el( "div" , {
      class: "accordion-collapse collapse" + ( shown ? " show" : "" ),
      attrs: { id: id },
      children: [ body ],
    } );
    collapse.addEventListener( "show.bs.collapse" , () => this.open.add( service.provider ) );
    collapse.addEventListener( "hide.bs.collapse" , () => this.open.delete( service.provider ) );
    return Dom.el( "div" , {
      class: "accordion-item",
      attrs: { "data-key": service.provider },
      children: [ Dom.el( "h4" , { class: "accordion-header" , children: [ header ] } ) , collapse ],
    } );
  },

  toolbar( service ) {
    if ( !service.can_refresh ) {
      return Dom.el( "p" , { class: "small text-body-secondary" , text: this.text( "no_list" ) } );
    }
    const refresh = Dom.el( "button" , {
      class: "btn btn-sm btn-outline-primary",
      attrs: { type: "button" },
      children: [
        Dom.el( "i" , { class: "bi bi-arrow-clockwise me-1" , attrs: { "aria-hidden": "true" } } ),
        Dom.el( "span" , { text: this.text( "refresh" ) } ),
      ],
      on: { click: () => this.refresh( service ) },
    } );
    if ( !service.has_key ) refresh.disabled = true;
    const when = service.refreshed_at
      ? Dom.el( "span" , { class: "small text-body-secondary" , children: [
        document.createTextNode( this.text( "checked" ) + " " ),
        Dom.when( service.refreshed_at ),
      ] } )
      : Dom.el( "span" , { class: "small text-body-secondary" , text: this.text( service.has_key ? "never_checked" : "needs_key" ) } );
    return Dom.el( "div" , { class: "mb-3" , children: [
      Dom.el( "div" , { class: "d-flex flex-wrap align-items-center gap-2" , children: [ refresh , when ] } ),
      service.refresh_error
        ? Dom.el( "div" , { class: "alert alert-warning small mt-2 mb-0" , attrs: { role: "alert" } , text: this.text( "refresh_failed" , { reason: service.refresh_error } ) } )
        : null,
    ].filter( Boolean ) } );
  },

  // The models here: on ones in everyone's picker, off ones kept for later.
  table( service ) {
    // The server lists them newest first: the first one on is the default.
    const firstOn = service.models.find( ( model ) => model.on );
    const rows = service.models.map( ( model ) => {
      const flags = [
        model === firstOn ? Dom.badge( this.text( "newest" ) , "success" ) : null,
        model.builtin ? null : Dom.badge( this.text( "added" ) , "info" ),
        model.retires ? Dom.badge( this.text( "retires" , { date: model.retires } ) , "warning" ) : null,
        model.listed === false ? Dom.badge( this.text( "unlisted" ) , "warning" ) : null,
      ].filter( Boolean );
      const name = Dom.el( "td" , { children: [
        Dom.el( "div" , { class: "fw-semibold" , text: model.label } ),
        Dom.el( "div" , { class: "small text-body-secondary text-break" , children: [ Dom.el( "code" , { text: model.id } ) ] } ),
        flags.length ? Dom.el( "div" , { class: "d-flex flex-wrap gap-1 mt-1" , children: flags } ) : null,
      ].filter( Boolean ) } );
      const test = model.test
        ? Dom.el( "td" , { children: [
          Dom.badge( this.text( model.test.ok ? "test_ok" : "test_failed" ) , model.test.ok ? "success" : "danger" ),
          Dom.el( "div" , { class: "small text-body-secondary" , text: model.test.note } ),
          Dom.el( "div" , { class: "small text-body-secondary" , children: [ Dom.when( model.test.at ) ] } ),
        ] } )
        : Dom.el( "td" , { class: "small text-body-secondary" , text: this.text( "untested" ) } );
      const switchId = "ai-model-on-" + service.provider + "-" + model.id.replace( /[^A-Za-z0-9_-]/g , "_" );
      const box = Dom.el( "input" , {
        class: "form-check-input",
        attrs: { id: switchId , type: "checkbox" , role: "switch" },
      } );
      box.checked = model.on;
      box.addEventListener( "change" , () => this.switch( service , model , box ) );
      const on = Dom.el( "td" , { children: [ Dom.el( "div" , { class: "form-check form-switch mb-0" , children: [
        box,
        Dom.el( "label" , { class: "form-check-label visually-hidden" , attrs: { for: switchId } , text: this.text( "on_label" , { name: model.label } ) } ),
      ] } ) ] } );
      const testButton = service.has_key && service.provider !== "photocraft" ? Dom.el( "button" , {
        class: "btn btn-sm btn-outline-secondary",
        attrs: { type: "button" },
        text: this.text( "test" ),
        on: { click: () => this.test( service , model ) },
      } ) : null;
      return Dom.el( "tr" , {
        class: model.on ? "" : "text-body-secondary",
        attrs: { "data-key": model.id },
        children: [ name , test , on , Dom.el( "td" , { children: [ Dom.rowActions( model.label , [ testButton ] ) ] } ) ],
      } );
    } );
    const head = Dom.el( "thead" , { children: [ Dom.el( "tr" , { children: [
      Dom.el( "th" , { attrs: { scope: "col" } , text: this.text( "table_model" ) } ),
      Dom.el( "th" , { attrs: { scope: "col" } , text: this.text( "table_test" ) } ),
      Dom.el( "th" , { attrs: { scope: "col" } , text: this.text( "table_on" ) } ),
      Dom.el( "th" , { attrs: { scope: "col" } , text: I18n.get( "ai.table_actions" ) } ),
    ] } ) ] } );
    return Dom.el( "div" , { class: "table-responsive" , children: [
      Dom.el( "table" , { class: "table align-middle mb-0" , children: [ head , Dom.el( "tbody" , { children: rows } ) ] } ),
    ] } );
  },

  // What the last refresh found that is not here yet, with a filter once
  // there are more than fit (fal lists a hundred).
  found( service ) {
    const holder = Dom.el( "div" , { class: "mt-4" } );
    holder.appendChild( Dom.el( "h5" , { class: "h6" , text: this.text( "new_heading" , { service: service.label } ) } ) );
    if ( !service.new.length ) {
      holder.appendChild( Dom.el( "p" , { class: "small text-body-secondary mb-0" , text: this.text( service.refreshed_at ? "nothing_new" : "refresh_first" ) } ) );
      return holder;
    }
    holder.appendChild( Dom.el( "p" , { class: "small text-body-secondary" , text: this.text( "new_help" ) } ) );
    const list = Dom.el( "div" , { class: "list-group" } );
    const more = Dom.el( "p" , { class: "small text-body-secondary mt-2 mb-0" } );
    const paint = () => {
      const words = ( this.filters[ service.provider ] || "" ).toLowerCase().split( /\s+/ ).filter( Boolean );
      const matches = service.new.filter( ( each ) => {
        const text = ( each.id + " " + each.label + " " + each.description ).toLowerCase();
        return words.every( ( word ) => text.includes( word ) );
      } );
      Dom.swap( list , ...matches.slice( 0 , this.SHOWN ).map( ( each ) => this.foundRow( service , each ) ) );
      Dom.text( more , matches.length > this.SHOWN ? this.text( "more" , { count: matches.length - this.SHOWN } ) : ( matches.length ? "" : this.text( "no_match" ) ) );
    };
    if ( service.new.length > this.SHOWN ) {
      const filterId = "ai-models-filter-" + service.provider;
      const filter = Dom.el( "input" , {
        class: "form-control form-control-sm mb-2",
        attrs: { id: filterId , type: "search" , autocomplete: "off" , placeholder: this.text( "filter" ) , "aria-label": this.text( "filter" ) },
      } );
      filter.value = this.filters[ service.provider ] || "";
      filter.addEventListener( "input" , () => {
        this.filters[ service.provider ] = filter.value;
        paint();
      } );
      holder.appendChild( filter );
    }
    holder.appendChild( list );
    holder.appendChild( more );
    paint();
    return holder;
  },

  foundRow( service , each ) {
    const add = Dom.el( "button" , {
      class: "btn btn-sm btn-outline-primary flex-shrink-0",
      attrs: { type: "button" , "aria-label": this.text( "add_label" , { name: each.label } ) },
      text: this.text( "add" ),
      on: { click: () => this.add( service , each.id ) },
    } );
    return Dom.el( "div" , {
      class: "list-group-item d-flex align-items-start gap-2",
      attrs: { "data-key": each.id },
      children: [
        Dom.el( "div" , { class: "flex-grow-1 min-w-0" , children: [
          Dom.el( "div" , { class: "fw-semibold" , text: each.label } ),
          Dom.el( "div" , { class: "small text-break" , children: [ Dom.el( "code" , { text: each.id } ) ] } ),
          each.description ? Dom.el( "div" , { class: "small text-body-secondary" , text: each.description } ) : null,
          each.retires ? Dom.badge( this.text( "retires" , { date: each.retires } ) , "warning" ) : null,
        ].filter( Boolean ) } ),
        add,
      ],
    } );
  },

  // For a model the list leaves out (Gemini's is told by name), or one a
  // service has not listed yet.
  byName( service ) {
    const inputId = "ai-models-id-" + service.provider;
    const input = Dom.el( "input" , {
      class: "form-control form-control-sm",
      attrs: { id: inputId , type: "text" , maxlength: "200" , required: "" , spellcheck: "false" , autocomplete: "off" , placeholder: this.text( "by_name_placeholder" ) },
    } );
    const form = Dom.el( "form" , { class: "mt-4" , attrs: { autocomplete: "off" } , children: [
      Dom.el( "label" , { class: "form-label small" , attrs: { for: inputId } , text: this.text( "by_name" ) } ),
      Dom.el( "div" , { class: "input-group input-group-sm" , children: [
        input,
        Dom.el( "button" , { class: "btn btn-outline-primary" , attrs: { type: "submit" } , text: this.text( "add" ) } ),
      ] } ),
    ] } );
    Dom.onSubmit( form , async ( event ) => {
      event.preventDefault();
      await this.add( service , input.value.trim() , input );
    } );
    return form;
  },

  async refresh( service ) {
    try {
      this.show( await Api.refreshAiModels( service.provider ) );
    } catch ( error ) {
      App.showError( error.message );
      await this.load();
      return;
    }
    const changes = this.view.changes || [];
    Dom.toast( changes.length ? changes.join( "; " ) : this.text( "refreshed" ) , "ok" );
  },

  async add( service , modelId , input ) {
    if ( !modelId ) return;
    try {
      this.show( await Api.addAiModel( service.provider , modelId ) );
    } catch ( error ) {
      if ( input ) Dom.fieldError( input , error.message );
      else App.showError( error.message );
      return;
    }
    // Undo takes it back out of the picker; it stays listed, switched off.
    Undo.record( {
      label: this.text( "undo_added" , { name: modelId } ),
      toast: true,
      undo: async () => { this.show( await Api.switchAiModel( service.provider , modelId , false ) ); },
      redo: async () => { this.show( await Api.switchAiModel( service.provider , modelId , true ) ); },
    } );
  },

  async switch( service , model , box ) {
    const on = box.checked;
    try {
      this.show( await Api.switchAiModel( service.provider , model.id , on ) );
    } catch ( error ) {
      box.checked = !on;
      App.showError( error.message );
      return;
    }
    Undo.record( {
      label: this.text( on ? "undo_on" : "undo_off" , { name: model.label } ),
      undo: async () => { this.show( await Api.switchAiModel( service.provider , model.id , !on ) ); },
      redo: async () => { this.show( await Api.switchAiModel( service.provider , model.id , on ) ); },
    } );
  },

  async test( service , model ) {
    try {
      this.show( await Api.testAiModel( service.provider , model.id ) );
    } catch ( error ) {
      App.showError( error.message );
      return;
    }
    const now = this.view.services.find( ( each ) => each.provider === service.provider );
    const row = now && now.models.find( ( each ) => each.id === model.id );
    if ( row && row.test ) Dom.toast( this.text( row.test.ok ? "tested_ok" : "tested_failed" , { name: model.label } ) , row.test.ok ? "ok" : "error" );
  },
};
