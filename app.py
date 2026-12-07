function doPost(e) {
  try {
    var data = JSON.parse(e.postData.contents);
    var miCorreo = (Session.getEffectiveUser().getEmail() || "").toLowerCase();

    if (data.accion === "probar") {
      GmailApp.getInboxUnreadCount();
      return responder({ ok: true, correo: miCorreo });
    }

    if (data.accion === "enviar") {
      var opciones = {};
      if (data.htmlBody) opciones.htmlBody = data.htmlBody;
      if (data.adjuntos && data.adjuntos.length > 0) {
        opciones.attachments = data.adjuntos.map(function(a) {
          return Utilities.newBlob(Utilities.base64Decode(a.b64), a.mime || "application/octet-stream", a.nombre);
        });
      }
      GmailApp.sendEmail(data.para, data.asunto, data.mensaje || "", opciones);
      return responder({ ok: true, correo: miCorreo });
    }

    if (data.accion === "buscar") {
      var limite = data.limite || 25;
      var termino = data.termino || "";
      var termLow = termino.toLowerCase();
      var hilos = GmailApp.search(termino, 0, limite);
      var lista = [];

      for (var i = 0; i < hilos.length && lista.length < limite; i++) {
        var msgs = hilos[i].getMessages();
        var elegido = null;
        for (var k = msgs.length - 1; k >= 0; k--) {
          var mCand = msgs[k];
          var remLow = (mCand.getFrom() || "").toLowerCase();
          var txtLow = ((mCand.getPlainBody() || "") + " " + (mCand.getSubject() || "")).toLowerCase();
          if (remLow.indexOf(miCorreo) === -1 && txtLow.indexOf(termLow) !== -1) {
            elegido = mCand;
            break;
          }
        }
        if (!elegido) elegido = msgs[msgs.length - 1];

        var adjsMeta = [];
        var rawAdjs = elegido.getAttachments();
        for (var j = 0; j < rawAdjs.length; j++) {
          adjsMeta.push({
            idx: j,
            nombre: rawAdjs[j].getName(),
            mime: rawAdjs[j].getContentType() || "application/octet-stream",
            tamano: rawAdjs[j].getSize()
          });
        }

        lista.push({
          msg_id: elegido.getId(),
          remitente: elegido.getFrom() || "Desconocido",
          asunto: elegido.getSubject() || "(Sin asunto)",
          timestamp: Math.floor(elegido.getDate().getTime() / 1000),
          cuerpo_html: elegido.getBody() || "",
          cuerpo_txt: elegido.getPlainBody() || "",
          adjuntos_meta: adjsMeta
        });
      }
      return responder({ ok: true, correo: miCorreo, resultados: lista });
    }

    if (data.accion === "descargar_adjuntos") {
      var msg = GmailApp.getMessageById(data.msg_id);
      var out = [];
      if (msg) {
        var atts = msg.getAttachments();
        for (var x = 0; x < atts.length; x++) {
          if (atts[x].getSize() <= 12 * 1024 * 1024) {
            out.push({
              nombre: atts[x].getName(),
              mime: atts[x].getContentType() || "application/octet-stream",
              b64: Utilities.base64Encode(atts[x].getBytes())
            });
          }
        }
      }
      return responder({ ok: true, adjuntos: out });
    }

    return responder({ ok: false, error: "Accion no reconocida" });
  } catch (err) {
    return responder({ ok: false, error: err.toString() });
  }
}

function responder(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
