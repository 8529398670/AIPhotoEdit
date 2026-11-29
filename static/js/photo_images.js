// Getting a photo's image to the server: measured, given a thumbnail, and sent
// in pieces like any file (see files.js), with purpose "photo" so it stays off
// the Files screen until a photo or a new version takes it.
//
// The server never decodes an image, so the page does what needs decoding:
// the size, and the thumbnail. Both go through createImageBitmap, which turns
// a phone photo the right way up (EXIF orientation) the way an <img> shows it.
const PhotoImages = {
  thumbEdge: 480,
  attempts: 5,
  retryWait: 2000,

  // Decoded, upright. A format this browser cannot read (HEIC outside Safari)
  // is said in words rather than as the browser's own error.
  async decode( blob ) {
    try {
      return await createImageBitmap( blob , { imageOrientation: "from-image" } );
    } catch ( error ) {
      throw new Error( I18n.get( "photos.unsupported" ) );
    }
  },

  // A JPEG of source (an ImageBitmap or a canvas) no wider or taller than
  // edge, on white, since a JPEG has no transparency.
  async shrink( source , edge , quality ) {
    const scale = Math.min( 1 , edge / Math.max( source.width , source.height ) );
    const canvas = document.createElement( "canvas" );
    canvas.width = Math.max( 1 , Math.round( source.width * scale ) );
    canvas.height = Math.max( 1 , Math.round( source.height * scale ) );
    const context = canvas.getContext( "2d" );
    context.fillStyle = "#fff";
    context.fillRect( 0 , 0 , canvas.width , canvas.height );
    context.imageSmoothingQuality = "high";
    context.drawImage( source , 0 , 0 , canvas.width , canvas.height );
    return this.toBlob( canvas , "image/jpeg" , quality || 0.85 );
  },

  toBlob( canvas , type , quality ) {
    return new Promise( ( resolve , reject ) => {
      canvas.toBlob( ( blob ) => blob ? resolve( blob ) : reject( new Error( I18n.get( "photos.encode_failed" ) ) ) , type , quality );
    } );
  },

  // Sends blob as one file and answers its id. progress( sent , total ) after
  // each piece; cancelled() is asked before each. A file given up on is
  // deleted, so it does not hold quota until the sweep.
  async send( blob , name , progress , cancelled ) {
    const created = await Api.createFile( name , blob.size , blob.type , "photo" );
    try {
      let next = 0;
      while ( next < created.chunks ) {
        if ( cancelled && cancelled() ) throw new Error( I18n.get( "photos.cancelled" ) );
        next = await this.sendPiece( created , blob , next );
        if ( progress ) progress( Math.min( next * created.chunk_bytes , blob.size ) , blob.size );
      }
      await Api.finishFile( created.id );
      return created.id;
    } catch ( error ) {
      await Api.deleteFile( created.id ).catch( () => {} );
      throw error;
    }
  },

  // As Files.sendPiece: the server says which piece comes next.
  async sendPiece( created , blob , index ) {
    const start = index * created.chunk_bytes;
    const piece = blob.slice( start , start + created.chunk_bytes );
    for ( let attempt = 1 ; ; attempt++ ) {
      try {
        return ( await Api.sendFileChunk( created.id , index , piece ) ).received;
      } catch ( error ) {
        if ( error.status === 409 && error.payload && error.payload.received !== undefined ) return error.payload.received;
        const passing = !error.status || error.status === 429 || error.status >= 500;
        if ( !passing || attempt >= this.attempts ) throw error;
        await new Promise( ( resolve ) => setTimeout( resolve , this.retryWait * attempt ) );
      }
    }
  },

  // Everything a new photo or version needs: { file_id , thumb_id , width ,
  // height }. bitmap is blob decoded, when the caller has it already.
  async prepare( blob , name , progress , cancelled , bitmap ) {
    const image = bitmap || await this.decode( blob );
    const thumb = await this.shrink( image , this.thumbEdge );
    const size = { width: image.width , height: image.height };
    if ( !bitmap && image.close ) image.close();
    const fileId = await this.send( blob , name , progress , cancelled );
    let thumbId;
    try {
      thumbId = await this.send( thumb , "thumb-" + name.replace( /\.[^.]*$/ , "" ) + ".jpg" , null , cancelled );
    } catch ( error ) {
      await Api.deleteFile( fileId ).catch( () => {} );
      throw error;
    }
    return { file_id: fileId , thumb_id: thumbId , width: size.width , height: size.height };
  },

  // "Family 2026.jpg" -> "Family 2026": a photo's first title.
  titleOf( name ) {
    return ( name || "" ).replace( /\.[^.]*$/ , "" ).trim().slice( 0 , 120 ) || I18n.get( "photos.untitled" );
  },
};
