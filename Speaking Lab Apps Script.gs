const MAX_BYTES = 10 * 1024 * 1024;

function doPost(e) {
  let lock;
  try {
    const raw = e && e.postData && e.postData.contents;
    if (!raw || raw.length > 15 * 1024 * 1024) return reply(false, 'payload_size');

    const request = JSON.parse(raw);
    if (!request || typeof request !== 'object') return reply(false, 'invalid_request');

    const props = PropertiesService.getScriptProperties();
    const secret = props.getProperty('UPLOAD_TOKEN');
    if (!secret || request.token !== secret) return reply(false, 'unauthorized');
    const recipient = (props.getProperty('RECIPIENT_EMAIL') || '').trim();
    if (!/^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/.test(recipient)) {
      return reply(false, 'recipient_not_configured');
    }

    const id = request.id;
    const files = request.files;
    if (typeof id !== 'string' || !/^[a-f0-9-]{24,64}$/i.test(id) ||
        !Array.isArray(files) || files.length < 1 || files.length > 50) {
      return reply(false, 'invalid_submission');
    }

    const student = field(request.student, 120);
    const group = field(request.group, 80);
    const test = field(request.test, 120);
    if (!student || !group || !test) return reply(false, 'missing_details');

    const submitted = props.getProperty('submission:' + id);
    if (submitted) return reply(submitted === 'sent', submitted);

    let totalSize = 0;
    const attachments = [];
    for (const file of files) {
      if (!file || typeof file.name !== 'string' || typeof file.base64 !== 'string' ||
          !file.base64 || file.name.length > 160 || /[\\/:\x00-\x1f]/.test(file.name)) {
        return reply(false, 'invalid_attachment');
      }
      const mime = /\.mp3$/i.test(file.name) ? 'audio/mpeg' :
                   file.name === 'answers.txt' ? 'text/plain' : '';
      if (!mime) return reply(false, 'invalid_attachment');
      const bytes = Utilities.base64Decode(file.base64);
      totalSize += bytes.length;
      if (!bytes.length || totalSize > MAX_BYTES) return reply(false, 'attachment_size');
      attachments.push(Utilities.newBlob(bytes, mime, file.name));
    }

    lock = LockService.getScriptLock();
    if (!lock.tryLock(5000)) return reply(false, 'busy');
    const key = 'submission:' + id;
    const state = props.getProperty(key);
    if (state) return reply(state === 'sent', state);
    if (MailApp.getRemainingDailyQuota() < 1) return reply(false, 'mail_quota');

    // A retry must not send again if execution stopped during MailApp.sendEmail.
    props.setProperty(key, 'delivery_unknown');
    MailApp.sendEmail({
      to: recipient,
      subject: 'Speaking Lab — ' + student + ' · ' + group + ' · ' + test,
      body: ['Student: ' + student, 'Group: ' + group, 'Test: ' + test,
             'Submission ID: ' + id].join('\n'),
      attachments: attachments
    });
    props.setProperty(key, 'sent');
    return reply(true, 'sent');
  } catch (_) {
    return reply(false, 'submission_error');
  } finally {
    if (lock && lock.hasLock()) lock.releaseLock();
  }
}

function field(value, limit) {
  return typeof value === 'string' ? value.replace(/[\r\n\x00-\x1f]/g, ' ').trim().slice(0, limit) : '';
}

function reply(ok, status) {
  return ContentService.createTextOutput(JSON.stringify({ok, status}))
    .setMimeType(ContentService.MimeType.JSON);
}
