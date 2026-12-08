const form = document.getElementById('form');
const urlInput = document.getElementById('url');
const qualitySelect = document.getElementById('quality');
const submitBtn = document.getElementById('submit');
const segs = Array.from(document.querySelectorAll('.seg'));

const statusCard = document.getElementById('status');
const stageLabel = document.getElementById('stage-label');
const titleEl = document.getElementById('title');
const percentEl = document.getElementById('percent');
const barFill = document.getElementById('bar-fill');
const metaEl = document.getElementById('meta');
const resultBox = document.getElementById('result');
const fileLine = document.getElementById('file-line');
const downloadLink = document.getElementById('download');
const errorBox = document.getElementById('error-box');
const errorText = document.getElementById('error-text');
const errorHint = document.getElementById('error-hint');

let mode = 'video';
let pollTimer = null;

const STAGES = {
  queued: 'في الطابور',
  metadata: 'بنجيب بيانات الفيديو',
  downloading: 'بنحمّل',
  processing: 'بنجهّز الملف',
  done: 'تم التحميل',
  error: 'حصلت مشكلة',
};

const KIND_TEXT = {
  youtube_bot: 'يوتيوب رفض السيرفر ده بطلب تسجيل دخول. محتاج كوكيز حساب أو بروكسي، مش عيب في اللينك.',
  login_required: 'الموقع ده محتاج تسجيل دخول، فمش هينفع من غير كوكيز حساب.',
  blocked: 'المنصة رفضت الطلب، وده غالبًا لأنها بتمنع سيرفرات الاستضافة.',
  unsupported: 'الموقع ده مش مدعوم.',
  bad_url: 'اللينك مش صح.',
  unavailable: 'الفيديو مش متاح (متمسوح أو ممنوع في المنطقة).',
  private: 'الفيديو خاص.',
  format: 'الجودة دي مش متاحة للفيديو ده.',
  too_big: 'حجم الملف أكبر من الحد المسموح على السيرفر.',
  rate_limited: 'الموقع بيعمل حد لعدد الطلبات، جرّب بعد شوية.',
  forbidden: 'الموقع رفض الوصول (403).',
  not_found: 'الصفحة مش موجودة.',
  timeout: 'التحميل خد وقت أطول من المسموح.',
  ffmpeg: 'ffmpeg مش متسطّب على السيرفر.',
  unknown: 'التحميل فشل.',
};

segs.forEach((btn) => {
  btn.addEventListener('click', () => {
    mode = btn.dataset.mode;
    segs.forEach((b) => {
      const on = b === btn;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    });
  });
});

function humanSize(bytes) {
  if (!bytes) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  return `${n.toFixed(1)} ${units[i]}`;
}

function reset() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  statusCard.hidden = false;
  resultBox.hidden = true;
  errorBox.hidden = true;
  document.querySelector('.bar').hidden = false;
  titleEl.hidden = false;
  barFill.style.width = '0%';
  percentEl.textContent = '0%';
  metaEl.textContent = '';
  titleEl.textContent = '\u00a0';
  stageLabel.textContent = STAGES.queued;
}

function showError(job) {
  stageLabel.textContent = STAGES.error;
  percentEl.textContent = '';
  document.querySelector('.bar').hidden = true;
  titleEl.hidden = true;
  errorBox.hidden = false;
  errorHint.textContent = KIND_TEXT[job.kind] || job.hint || 'التحميل فشل.';
  const raw = (job.error || '').replace(/^ERROR:\s*/, '');
  errorText.textContent = raw.length > 320 ? `${raw.slice(0, 320)}...` : raw;
}

function render(job) {
  stageLabel.textContent = STAGES[job.stage] || job.stage;
  if (job.title) titleEl.textContent = job.title;

  const pct = Math.max(0, Math.min(100, job.percent || 0));
  percentEl.textContent = `${Math.round(pct)}%`;
  barFill.style.width = `${pct}%`;

  const bits = [];
  if (job.extractor) bits.push(job.extractor);
  if (job.filesize) bits.push(humanSize(job.filesize));
  if (job.speed) bits.push(job.speed);
  if (job.eta) bits.push(`باقي ${job.eta}`);
  metaEl.textContent = bits.join(' · ');

  if (job.status === 'error') { showError(job); return; }

  if (job.status === 'done' && job.has_file) {
    resultBox.hidden = false;
    fileLine.textContent = `${job.filename} (${humanSize(job.filesize)})`;
    downloadLink.href = `/api/jobs/${job.id}/file`;
    downloadLink.setAttribute('download', job.filename || '');
  }
}

async function poll(id) {
  try {
    const res = await fetch(`/api/jobs/${id}`, { cache: 'no-store' });
    const job = await res.json();
    render(job);
    if (job.status === 'done' || job.status === 'error') {
      submitBtn.disabled = false;
      submitBtn.textContent = 'حمّل ملف تاني';
      return;
    }
  } catch (err) {
    errorBox.hidden = false;
    errorText.textContent = 'الاتصال بالسيرفر اتقطع.';
    errorHint.textContent = '';
  }
  pollTimer = setTimeout(() => poll(id), 900);
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const url = urlInput.value.trim();
  if (!url) return;

  reset();
  submitBtn.disabled = true;
  submitBtn.textContent = 'بيتحمّل...';
  stageLabel.textContent = STAGES.queued;

  try {
    const res = await fetch('/api/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, mode, quality: qualitySelect.value }),
    });
    const job = await res.json();
    if (!res.ok) {
      showError({ error: job.error || 'الطلب فشل.', kind: job.kind });
      submitBtn.disabled = false;
      submitBtn.textContent = 'حمّل الملف';
      return;
    }
    render(job);
    poll(job.id);
  } catch (err) {
    showError({ error: 'مش قادر أوصل للسيرفر.', kind: 'unknown' });
    submitBtn.disabled = false;
    submitBtn.textContent = 'حمّل الملف';
  }
});
