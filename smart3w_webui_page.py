"""Smart3W 搜索 API 控制台页面模板（单文件、无外部资源、CSP nonce 内联样式与脚本）。"""

PAGE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="referrer" content="no-referrer">
<title>Smart3W · 搜索 API 控制台</title>
<link rel="icon" href="data:,">
<style nonce="__CSP_NONCE__">
:root{
  --bg:#f2efe7;
  --surface:#fffdf8;
  --surface-2:#f8f5ee;
  --ink:#17211d;
  --muted:#65716a;
  --line:#ddd8cc;
  --line-strong:#c7c0b2;
  --brand:#0f6b5f;
  --brand-ink:#0a4a42;
  --brand-soft:#dbeee8;
  --danger:#a83a30;
  --danger-soft:#fbe5e1;
  --success:#126b47;
  --success-soft:#ddf2e7;
  --warn:#8a5512;
  --warn-soft:#fdf0d9;
  --shadow:0 1px 2px rgba(23,32,28,.05), 0 18px 40px -28px rgba(23,32,28,.32);
  --font-sans:"Avenir Next","Segoe UI Variable Text","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  --font-mono:"SFMono-Regular","Cascadia Code","Consolas","Liberation Mono",monospace;
}
*{box-sizing:border-box}
[hidden]{display:none !important}
html{scroll-behavior:smooth}
body{
  margin:0;
  min-height:100vh;
  background:var(--bg);
  color:var(--ink);
  font-family:var(--font-sans);
  font-size:14px;
  line-height:1.55;
  -webkit-font-smoothing:antialiased;
  text-rendering:optimizeLegibility;
}
body::before{
  content:"";
  position:fixed;
  inset:0;
  z-index:-2;
  pointer-events:none;
  background:
    radial-gradient(780px 420px at 8% -6%, rgba(15,107,95,.11), transparent 66%),
    radial-gradient(720px 480px at 100% 10%, rgba(196,138,49,.10), transparent 62%),
    linear-gradient(180deg, #f5f2eb 0%, #f0ede4 100%);
}
::selection{background:#c9e7dc;color:#0c2c25}
button,input,select{font:inherit}
button{color:inherit}
a{color:inherit}
:focus-visible{outline:3px solid rgba(15,107,95,.35);outline-offset:2px}
.sr-only{position:absolute !important;width:1px !important;height:1px !important;padding:0 !important;margin:-1px !important;overflow:hidden !important;clip:rect(0,0,0,0) !important;white-space:nowrap !important;border:0 !important}
.mono{font-family:var(--font-mono)}
.eyebrow{margin:0 0 12px;font-size:11px;line-height:1.4;font-weight:700;letter-spacing:.18em;text-transform:uppercase;color:#9ed8c6}
.eyebrow.dark{color:var(--brand);margin-bottom:8px}
/* Buttons */
.btn{
  display:inline-flex;
  align-items:center;
  justify-content:center;
  gap:7px;
  min-height:36px;
  padding:8px 14px;
  border:1px solid transparent;
  border-radius:10px;
  background:transparent;
  font-size:13px;
  font-weight:650;
  line-height:1.2;
  text-decoration:none;
  white-space:nowrap;
  cursor:pointer;
  transition:background .16s ease,border-color .16s ease,color .16s ease,transform .16s ease,box-shadow .16s ease;
}
.btn:hover{transform:translateY(-1px)}
.btn:active{transform:translateY(0)}
.btn:disabled{opacity:.48;cursor:not-allowed;transform:none}
.btn-primary{background:var(--brand);color:#fff;border-color:var(--brand);box-shadow:0 8px 16px -10px rgba(15,107,95,.65)}
.btn-primary:hover{background:var(--brand-ink);border-color:var(--brand-ink)}
.btn-ghost{background:rgba(255,253,248,.72);border-color:var(--line);color:var(--ink)}
.btn-ghost:hover{background:#fffdf8;border-color:var(--line-strong)}
.btn-outline{background:transparent;border-color:var(--line-strong);color:var(--ink)}
.btn-outline:hover{background:#fff;border-color:#9f9889}
.btn-small{min-height:30px;padding:6px 11px;border-radius:8px;font-size:12px}
.btn-add{height:38px;min-height:38px;padding:0 15px;border-radius:9px}
.link-btn{display:inline-flex;align-items:center;justify-content:center;border:0;background:transparent;border-radius:6px;padding:4px 7px;font-size:11.5px;font-weight:650;color:var(--brand);cursor:pointer;white-space:nowrap;transition:background .15s ease,color .15s ease}
.link-btn:hover{background:var(--brand-soft)}
.link-btn.danger{color:#a13b31}
.link-btn.danger:hover{background:var(--danger-soft)}
.link-btn:disabled{opacity:.45;cursor:not-allowed}
/* Brand */
.brand{display:inline-flex;align-items:center;gap:11px;min-width:0}
.brand-mark{
  position:relative;
  flex:0 0 auto;
  width:38px;
  height:38px;
  border-radius:12px;
  background:var(--brand);
  color:#fff;
  display:inline-flex;
  align-items:center;
  justify-content:center;
  font-size:14px;
  font-weight:800;
  letter-spacing:-.04em;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.16),0 8px 18px -10px rgba(15,107,95,.65);
}
.brand-mark::after{content:"";position:absolute;right:-2px;top:-2px;width:8px;height:8px;border-radius:50%;background:#e1a23a;border:2px solid var(--bg)}
.brand-text{display:flex;flex-direction:column;line-height:1.25;min-width:0}
.brand-text strong{font-size:15px;font-weight:750;letter-spacing:-.01em}
.brand-text span{margin-top:2px;font-size:10.5px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.brand-on-dark .brand-mark{background:#2a8d7c;box-shadow:inset 0 0 0 1px rgba(255,255,255,.18)}
.brand-on-dark .brand-mark::after{border-color:#14372f}
.brand-on-dark .brand-text strong{color:#f6f2e7}
.brand-on-dark .brand-text span{color:rgba(246,242,231,.56)}
/* Boot */
.boot-shell{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:28px}
.boot-card{width:100%;max-width:390px;padding:30px 30px 28px;border:1px solid rgba(255,255,255,.7);border-radius:22px;background:var(--surface);box-shadow:var(--shadow);text-align:center}
.boot-brand{display:flex;justify-content:center;margin-bottom:22px}
.spinner{width:26px;height:26px;margin:0 auto 14px;border:3px solid #d8e8e1;border-top-color:var(--brand);border-radius:50%;animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.boot-text{margin:0;font-size:13px;color:var(--muted)}
.boot-error{margin:10px 0 0;padding:10px 12px;border-radius:10px;background:var(--danger-soft);color:#822d25;font-size:12.5px;line-height:1.65;word-break:break-word}
.boot-card .btn{margin-top:14px}
/* Login */
.login-shell{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:30px 24px}
.login-frame{
  width:100%;
  max-width:1060px;
  display:grid;
  grid-template-columns:1.06fr .94fr;
  border-radius:28px;
  overflow:hidden;
  background:var(--surface);
  border:1px solid rgba(255,255,255,.7);
  box-shadow:0 36px 90px -46px rgba(14,40,33,.55),0 2px 4px rgba(23,32,28,.05);
}
.login-art{
  position:relative;
  overflow:hidden;
  display:flex;
  flex-direction:column;
  gap:32px;
  padding:38px 40px 40px;
  color:#f4f1e7;
  background:
    radial-gradient(560px 340px at 92% -10%, rgba(91,183,158,.34), transparent 66%),
    linear-gradient(150deg,#193d34 0%,#102a23 58%,#0b1e1a 100%);
}
.login-art::after{
  content:"";
  position:absolute;
  right:-100px;
  bottom:-130px;
  width:330px;
  height:330px;
  border:1px solid rgba(255,255,255,.13);
  border-radius:50%;
  box-shadow:0 0 0 38px rgba(255,255,255,.035),0 0 0 78px rgba(255,255,255,.025);
  pointer-events:none;
}
.login-art > *{position:relative;z-index:1}
.login-art h1{margin:0 0 16px;font-size:clamp(29px,3.2vw,42px);line-height:1.2;letter-spacing:-.035em;font-weight:800;color:#fcf8ee}
.login-lead{margin:0;max-width:420px;font-size:13.5px;line-height:1.85;color:rgba(244,241,231,.7)}
.login-points{list-style:none;padding:0;margin:4px 0 0;display:flex;flex-direction:column;gap:16px}
.login-points li{display:flex;gap:13px;align-items:flex-start}
.point-no{flex:0 0 auto;width:30px;height:30px;border-radius:9px;border:1px solid rgba(255,255,255,.2);background:rgba(255,255,255,.06);display:inline-flex;align-items:center;justify-content:center;font-family:var(--font-mono);font-size:10.5px;font-weight:700;color:#a7dfcf}
.login-points strong{display:block;font-size:13px;font-weight:700;color:#f7f3e9;margin-bottom:3px}
.login-points p{margin:0;font-size:12px;line-height:1.7;color:rgba(244,241,231,.6)}
.login-card{padding:46px 42px;display:flex;flex-direction:column;justify-content:center;background:#fffdf8}
.login-card h2{margin:0 0 12px;font-size:28px;line-height:1.25;letter-spacing:-.03em;font-weight:800;color:var(--ink)}
.login-desc{margin:0 0 24px;font-size:13px;line-height:1.85;color:var(--muted)}
.login-field-label{display:block;margin-bottom:8px;font-size:12.5px;font-weight:700;color:#334039}
.login-input{width:100%;height:46px;padding:0 13px;border:1px solid var(--line-strong);border-radius:11px;background:#fff;color:var(--ink);font-size:14px;outline:none;transition:border-color .16s ease,box-shadow .16s ease}
.login-input::placeholder{color:#99958a}
.login-input:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(15,107,95,.14)}
.field-hint{margin:9px 0 0;font-size:11.5px;line-height:1.7;color:#858177}
.form-error{margin:13px 0 0;padding:9px 11px;border:1px solid #f0c4be;border-radius:9px;background:var(--danger-soft);color:#832d25;font-size:12.5px;line-height:1.65;word-break:break-word}
.btn-login{width:100%;height:46px;min-height:46px;margin-top:18px;border-radius:11px;font-size:14px}
.login-foot{margin:20px 0 0;padding-top:16px;border-top:1px dashed var(--line);font-size:11.5px;line-height:1.75;color:#878378}
/* App shell */
.topbar{max-width:1160px;margin:0 auto;padding:24px 24px 10px;display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
.topbar-right{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.version-pill{padding:5px 10px;border:1px solid var(--line);border-radius:999px;background:rgba(255,253,248,.7);font-family:var(--font-mono);font-size:11px;font-weight:600;color:var(--muted);white-space:nowrap}
.shell{max-width:1160px;margin:0 auto;padding:8px 24px 36px}
.banner{margin:12px 0 0;padding:12px 15px;border-radius:12px;font-size:12.5px;line-height:1.7;border:1px solid transparent;word-break:break-word}
.banner-warning{background:var(--warn-soft);border-color:#ecd2a3;color:#77470c}
.banner-info{background:#eaf4f1;border-color:#b9dcd3;color:#0f5a4f}
/* Hero */
.hero{
  position:relative;
  overflow:hidden;
  display:grid;
  grid-template-columns:minmax(0,1.22fr) minmax(290px,.78fr);
  gap:36px;
  align-items:center;
  margin:16px 0 36px;
  padding:38px 38px;
  border-radius:26px;
  color:#f4f1e7;
  background:
    radial-gradient(760px 400px at 93% -30%, rgba(91,183,158,.34), transparent 64%),
    linear-gradient(135deg,#183c33 0%,#102a23 58%,#0b1f1b 100%);
  box-shadow:0 26px 54px -34px rgba(11,40,32,.8);
}
.hero::after{
  content:"";
  position:absolute;
  right:-72px;
  bottom:-150px;
  width:330px;
  height:330px;
  border:1px solid rgba(255,255,255,.12);
  border-radius:50%;
  box-shadow:0 0 0 38px rgba(255,255,255,.035),0 0 0 78px rgba(255,255,255,.022);
  pointer-events:none;
}
.hero > *{position:relative;z-index:1}
.hero h1{margin:0 0 18px;font-size:clamp(31px,3.7vw,48px);line-height:1.16;letter-spacing:-.035em;font-weight:800;color:#fcf8ee}
.hero-lead{margin:0;max-width:580px;font-size:14px;line-height:1.85;color:rgba(244,241,231,.72)}
.stats{display:flex;flex-wrap:wrap;gap:26px 38px;margin-top:28px}
.stat strong{display:block;font-size:30px;line-height:1.08;font-weight:700;letter-spacing:-.03em;color:#b4e7d8;font-variant-numeric:tabular-nums}
.stat span{display:block;margin-top:6px;font-size:11.5px;color:rgba(244,241,231,.6);letter-spacing:.02em}
.strategy-card{
  align-self:center;
  padding:22px;
  border-radius:18px;
  border:1px solid rgba(255,255,255,.55);
  background:rgba(255,253,248,.97);
  color:var(--ink);
  box-shadow:0 20px 36px -24px rgba(0,0,0,.5);
}
.strategy-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
.strategy-label{font-size:12px;font-weight:700;letter-spacing:.05em;color:var(--muted)}
.mini-pill{flex:0 0 auto;padding:3px 8px;border:1px solid var(--line);border-radius:999px;background:var(--surface-2);font-size:10.5px;font-weight:650;color:#58655e;white-space:nowrap}
.select-wrap{position:relative}
.select-wrap::after{content:"▾";position:absolute;right:14px;top:50%;transform:translateY(-50%);pointer-events:none;font-size:12px;color:var(--muted)}
.select{width:100%;height:44px;appearance:none;-webkit-appearance:none;padding:0 38px 0 13px;border:1px solid var(--line-strong);border-radius:11px;background:#fff;color:var(--ink);font-size:13.5px;font-weight:650;cursor:pointer;outline:none;transition:border-color .16s ease,box-shadow .16s ease}
.select:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(15,107,95,.14)}
.strategy-note{margin:12px 0 15px;min-height:44px;font-size:12.5px;line-height:1.75;color:var(--muted)}
.strategy-foot{display:flex;align-items:center;gap:8px;padding-top:12px;border-top:1px dashed var(--line);font-size:11.5px;line-height:1.6;font-weight:650;color:var(--ink)}
.dot{flex:0 0 auto;width:7px;height:7px;border-radius:50%;background:#1a9870;box-shadow:0 0 0 3px rgba(26,152,112,.14)}
/* Section heading and chips */
.section-head{display:flex;align-items:flex-end;justify-content:space-between;gap:14px 22px;flex-wrap:wrap;margin-bottom:16px}
.section-head h2{margin:0 0 6px;font-size:24px;line-height:1.3;letter-spacing:-.025em;font-weight:800}
.section-sub{margin:0;max-width:720px;font-size:12.5px;line-height:1.75;color:var(--muted)}
.chip{display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border:1px solid transparent;border-radius:999px;font-size:11px;font-weight:650;line-height:1.45;white-space:nowrap}
.chip-free{background:#fdf0d5;border-color:#efd6a3;color:#85530a}
.chip-disabled{background:#eae7df;border-color:#d8d3c7;color:#66655e}
.chip-nokey{background:#fff0e2;border-color:#f2d5b8;color:#92501b}
.chip-ready{background:var(--brand-soft);border-color:#b9ded2;color:var(--brand-ink)}
.chip-cooling{background:#fff0e2;border-color:#f2d5b8;color:#92501b}
.chip-order{padding:7px 12px;background:rgba(255,253,248,.72);border-color:var(--line);color:#56635c;font-size:11.5px}
/* Provider cards */
.provider-list{display:flex;flex-direction:column;gap:14px}
.provider-card{position:relative;padding:20px 22px;border:1px solid var(--line);border-radius:18px;background:var(--surface);box-shadow:0 1px 2px rgba(23,32,28,.04);transition:border-color .18s ease,box-shadow .18s ease,opacity .18s ease,transform .18s ease,background .18s ease}
.provider-card:hover{border-color:var(--line-strong);box-shadow:0 16px 30px -26px rgba(23,32,28,.4)}
.provider-card.is-disabled{background:#f8f5ef}
.provider-card.is-disabled .provider-identity{opacity:.72}
.provider-card.is-dragging{opacity:.4}
.provider-card.drag-over-top{box-shadow:0 -4px 0 0 var(--brand),0 16px 30px -26px rgba(23,32,28,.4)}
.provider-card.drag-over-bottom{box-shadow:0 4px 0 0 var(--brand),0 16px 30px -26px rgba(23,32,28,.4)}
.provider-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;flex-wrap:wrap}
.provider-identity{display:flex;align-items:flex-start;gap:13px;flex:1 1 360px;min-width:0}
.drag-grip{
  flex:0 0 auto;
  width:18px;
  height:36px;
  margin-top:4px;
  border-radius:6px;
  cursor:grab;
  opacity:.72;
  background-color:transparent;
  background-image:radial-gradient(circle, currentColor 1.35px, transparent 1.7px);
  background-size:7px 7px;
  background-position:0 1px;
  background-repeat:repeat;
  color:#8f8a7e;
  transition:background-color .15s ease,opacity .15s ease;
  user-select:none;
  -webkit-user-select:none;
}
.drag-grip:hover{background-color:var(--surface-2);opacity:1}
.drag-grip:active{cursor:grabbing}
.monogram{flex:0 0 auto;width:46px;height:46px;border-radius:14px;display:inline-flex;align-items:center;justify-content:center;border:1px solid rgba(0,0,0,.05);font-size:12px;font-weight:800;letter-spacing:.03em;color:#0b5d52;background:var(--brand-soft)}
.tone-teal{background:#dbeee8;color:#0b5d52}
.tone-blue{background:#e1ebff;color:#2457a6}
.tone-violet{background:#ebe4ff;color:#5b3eb5}
.tone-amber{background:#fdeecf;color:#85560a}
.tone-cyan{background:#d8f0f4;color:#126778}
.tone-orange{background:#ffe6d1;color:#964812}
.tone-red{background:#fde2df;color:#a1302a}
.provider-info{min-width:0;flex:1 1 auto}
.title-row{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin-bottom:4px}
.rank{padding:2px 6px;border:1px solid var(--line);border-radius:6px;background:var(--surface-2);font-family:var(--font-mono);font-size:10.5px;font-weight:700;color:#7a756a;line-height:1.4}
.title-row h3{margin:0;font-size:16.5px;font-weight:750;line-height:1.4;letter-spacing:-.015em}
.provider-desc{margin:0 0 8px;font-size:12.5px;line-height:1.7;color:var(--muted)}
.provider-meta{display:flex;align-items:center;flex-wrap:wrap;gap:6px 13px;font-size:11.5px;line-height:1.7;color:var(--muted)}
.provider-meta code{padding:2px 6px;border:1px solid var(--line);border-radius:6px;background:var(--surface-2);color:#4b5751;font-family:var(--font-mono);font-size:10.8px;overflow-wrap:anywhere}
.docs-link{color:var(--brand);font-weight:650;text-decoration:none;border-bottom:1px dashed rgba(15,107,95,.45);transition:color .15s ease,border-color .15s ease}
.docs-link:hover{color:var(--brand-ink);border-bottom-color:var(--brand-ink)}
.provider-controls{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:10px 14px;margin-left:auto}
.toggles{display:flex;align-items:center;flex-wrap:wrap;gap:10px 14px}
.switch{display:inline-flex;align-items:center;gap:8px;font-size:12.2px;font-weight:650;color:#49564f;cursor:pointer;user-select:none;-webkit-user-select:none;white-space:nowrap}
.switch input{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
.slider{position:relative;flex:0 0 auto;width:36px;height:21px;border-radius:999px;background:#d3cec2;transition:background .18s ease}
.slider::after{content:"";position:absolute;left:3px;top:3px;width:15px;height:15px;border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.22);transition:transform .18s ease}
.switch input:checked + .slider{background:var(--brand)}
.switch input:checked + .slider::after{transform:translateX(15px)}
.switch.free-switch input:checked + .slider{background:#b47b18}
.switch input:focus-visible + .slider{outline:3px solid rgba(15,107,95,.3);outline-offset:2px}
.switch input:disabled + .slider{opacity:.5}
.order-btns{display:flex;align-items:center;gap:6px}
.icon-btn{display:inline-flex;align-items:center;justify-content:center;width:32px;height:32px;padding:0;border:1px solid var(--line);border-radius:9px;background:var(--surface-2);color:#3d4a44;font-size:13px;font-weight:700;line-height:1;cursor:pointer;transition:background .15s ease,border-color .15s ease,transform .15s ease,color .15s ease}
.icon-btn:hover:not(:disabled){background:#fff;border-color:var(--line-strong);color:var(--ink);transform:translateY(-1px)}
.icon-btn:disabled{opacity:.28;cursor:not-allowed}
/* Card body, keys, tests */
.provider-body{margin-top:16px;padding-top:15px;border-top:1px dashed var(--line)}
.keys-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:5px 12px;margin-bottom:9px}
.keys-title{margin:0;font-size:10.8px;font-weight:750;letter-spacing:.11em;text-transform:uppercase;color:var(--muted)}
.keys-hint{font-size:11px;line-height:1.6;color:#878377}
.key-list{display:flex;flex-direction:column;gap:7px}
.key-item{display:flex;flex-direction:column;gap:5px}
.key-row{display:flex;align-items:center;flex-wrap:wrap;gap:7px 9px;padding:7px 9px 7px 11px;border:1px solid #e5e0d5;border-radius:11px;background:var(--surface-2)}
.key-mask{font-family:var(--font-mono);font-size:12px;font-weight:650;color:#3c4842;overflow-wrap:anywhere}
.key-source{font-size:11px;line-height:1.5;color:#7d796e;overflow-wrap:anywhere}
.key-actions{display:flex;align-items:center;gap:4px;margin-left:auto;flex-wrap:wrap}
.empty-keys{margin-bottom:9px;padding:11px 13px;border:1px dashed var(--line-strong);border-radius:11px;background:var(--surface-2);font-size:12.2px;line-height:1.75;color:var(--muted)}
.empty-keys strong{color:var(--ink);font-weight:650}
.empty-keys code{padding:1px 5px;border:1px solid var(--line);border-radius:5px;background:#fffdf8;font-family:var(--font-mono);font-size:10.8px;color:#4b5751;overflow-wrap:anywhere}
.add-key-form{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-top:9px}
.key-input{flex:1 1 240px;min-width:0;height:38px;padding:0 11px;border:1px solid var(--line-strong);border-radius:9px;background:#fff;color:var(--ink);font-size:13px;outline:none;transition:border-color .16s ease,box-shadow .16s ease}
.key-input::placeholder{color:#9b978d;font-size:12px}
.key-input:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(15,107,95,.13)}
.searxng-config{display:flex;flex-direction:column;gap:9px}
.searxng-current{display:flex;align-items:center;flex-wrap:wrap;gap:7px 10px;padding:9px 11px;border:1px solid #e5e0d5;border-radius:10px;background:var(--surface-2)}
.searxng-source{font-size:11px;font-weight:700;color:#0e6b5d;white-space:nowrap}
.searxng-current code{font-family:var(--font-mono);font-size:11.6px;line-height:1.65;color:#3c4842;overflow-wrap:anywhere;word-break:break-all}
.searxng-form{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.searxng-form .key-input{flex:1 1 300px;font-family:var(--font-mono);font-size:12px}
.searxng-note{font-size:12.2px;line-height:1.8;color:var(--muted)}
.searxng-note code{padding:1px 5px;border:1px solid var(--line);border-radius:5px;background:var(--surface-2);font-family:var(--font-mono);font-size:10.8px;color:#4b5751;overflow-wrap:anywhere}
.provider-footer{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:9px 14px;margin-top:13px}
.footer-hint{font-size:11.2px;line-height:1.65;color:#858176}
.test-result{display:flex;align-items:flex-start;gap:9px;margin-top:9px;padding:10px 12px;border:1px solid transparent;border-radius:11px;font-size:12.2px;line-height:1.65;overflow-wrap:anywhere}
.test-result.compact{margin-top:0;padding:7px 10px;border-radius:9px;font-size:11.5px}
.test-result.ok{background:var(--success-soft);border-color:#b4ddc8;color:#0e5035}
.test-result.fail{background:var(--danger-soft);border-color:#ecbfb8;color:#7f2a22}
.test-result.testing{background:var(--surface-2);border-color:var(--line);color:var(--muted)}
.result-icon{flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;width:19px;height:19px;margin-top:1px;border-radius:50%;background:rgba(255,255,255,.55);font-size:10.5px;font-weight:800;line-height:1}
.result-body{min-width:0;flex:1 1 auto}
.result-title{font-weight:700}
.result-meta{margin-top:1px;font-size:11px;opacity:.8;overflow-wrap:anywhere}
.result-message{margin-top:3px;font-size:11.5px;opacity:.9;overflow-wrap:anywhere}
.runtime-section,.quota-section{margin-top:30px}
.cache-metrics-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:11px;margin:0 0 13px}
.cache-metric{padding:13px 14px;border:1px solid rgba(190,184,171,.68);border-radius:12px;background:rgba(255,255,255,.64)}
.cache-metric-label{font-size:11px;letter-spacing:.04em;color:#847f74;font-weight:700}
.cache-metric-value{margin-top:4px;font-family:Georgia,"Noto Serif SC",serif;font-size:24px;line-height:1.25;color:var(--ink);font-weight:600}
.cache-metric-detail{margin-top:4px;font-size:11px;line-height:1.65;color:#777267;overflow-wrap:anywhere}
.cache-metrics-events{margin:0;font-size:11px;line-height:1.75;color:#777267;overflow-wrap:anywhere}
.activity-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.activity-item{padding:10px 12px;border:1px solid rgba(190,184,171,.68);border-radius:10px;background:rgba(255,255,255,.64);font-size:11.5px;line-height:1.65;color:#625e55;overflow-wrap:anywhere}
.activity-item[data-status="failed"]{border-color:#ecbfb8;background:var(--danger-soft);color:#7f2a22}
.activity-item[data-status="cached"]{background:rgba(232,241,233,.7)}
.activity-head{display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px 12px}
.activity-name{font-weight:700;color:var(--ink)}
.activity-status{font-weight:700}
.activity-meta{margin-top:2px;color:#777267}
.activity-empty{margin:0;font-size:12px;color:var(--muted)}
.runtime-panel,.quota-panel{padding:20px 22px;border:1px solid rgba(190,184,171,.75);border-radius:18px;background:rgba(255,253,248,.88);box-shadow:0 14px 36px -28px rgba(35,43,36,.4)}
.runtime-intro{margin:0 0 14px;font-size:12.5px;line-height:1.75;color:var(--muted)}
.panel-intro{margin:0 0 13px;font-size:12.5px;line-height:1.75;color:var(--muted)}
.runtime-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:15px 16px}
.runtime-group{min-width:0}
.runtime-group-title{margin:0 0 9px;font-size:12px;font-weight:800;letter-spacing:.08em;color:#38604c;text-transform:uppercase}
.runtime-fields{display:flex;flex-direction:column;gap:9px}
.runtime-field{padding:10px 11px;border:1px solid var(--line);border-radius:12px;background:#fffdf8}
.runtime-field-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px}
.runtime-field label{font-size:12.4px;font-weight:700;color:#25342d}
.runtime-source{flex:0 0 auto;padding:1px 6px;border-radius:999px;font-size:10.5px;font-weight:700;background:var(--surface-2);color:#766f62}
.runtime-source.is-webui{background:#e2f4e9;color:#1f6b46}
.runtime-input-row{display:flex;align-items:center;gap:7px}
.runtime-input{width:100%;min-width:0;padding:7px 9px;border:1px solid var(--line);border-radius:9px;background:#fff;font-family:var(--font-mono);font-size:12.4px;color:#2c3732;outline:none}
.runtime-input:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(45,113,84,.12)}
.runtime-unit{flex:0 0 auto;font-size:11.4px;color:#807b70}
.runtime-desc{margin:6px 0 0;font-size:11.2px;line-height:1.6;color:#7c776c}
.runtime-meta{margin-top:4px;font-size:10.7px;color:#969083}
.runtime-actions{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:9px;margin-top:15px;padding-top:13px;border-top:1px solid var(--line)}
.runtime-status{margin-right:auto;font-size:11.5px;line-height:1.6;color:#7a756a}
.runtime-status.has-override{color:#1f6b46;font-weight:700}
.quota-banner{margin:0 0 13px;padding:11px 13px;border:1px solid #efd6a3;border-radius:11px;background:#fff6e2;font-size:12px;line-height:1.75;color:#694d20;overflow-wrap:anywhere}
.quota-banner.is-error{border-color:#ecbfb8;background:var(--danger-soft);color:#7f2a22}
.quota-toolbar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:9px 13px;margin-bottom:12px}
.quota-toolbar-note{font-size:11.3px;line-height:1.6;color:#847f74}
.quota-grid{display:grid;align-items:start;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
.quota-card{display:flex;flex-direction:column;gap:8px;min-width:0;padding:15px 16px;border:1px solid var(--line);border-radius:14px;background:#fffdf8}
.quota-card.is-unknown{border-color:#e6b8af;background:#fff8f5}
.quota-card.is-unavailable{background:#faf8f2}
.quota-card-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.quota-card-title{margin:0;font-size:14px;font-weight:800;line-height:1.45;color:#25342d}
.quota-badge{flex:0 0 auto;padding:2px 7px;border:1px solid #efd6a3;border-radius:999px;background:#fdf0d5;font-size:10px;font-weight:700;line-height:1.6;color:#85530a;white-space:nowrap}
.quota-badge.is-error{border-color:#ecbfb8;background:#fbe8e4;color:#8a342a}
.quota-badge.is-actual{border-color:#b8dcc9;background:#e4f4ea;color:#176445}
.quota-badge.is-muted{border-color:#ddd8cc;background:#f1eee5;color:#6f6a5f}
.quota-numbers{display:flex;align-items:flex-end;justify-content:space-between;flex-wrap:wrap;gap:6px 12px}
.quota-remain{display:flex;align-items:baseline;gap:6px;color:#162923}
.quota-remain strong{font-family:var(--font-mono);font-size:29px;line-height:1.15;letter-spacing:-.04em}
.quota-remain span{font-size:11.5px;color:var(--muted)}
.quota-used{font-size:11.5px;line-height:1.6;color:#68645a;text-align:right}
.quota-bar{-webkit-appearance:none;appearance:none;display:block;width:100%;height:7px;border:0;border-radius:999px;overflow:hidden;background:#ece8df}
.quota-bar::-webkit-progress-bar{border-radius:999px;background:#ece8df}
.quota-bar::-webkit-progress-value{border-radius:999px;background:linear-gradient(90deg,#1b9a79,#5fb79d)}
.quota-bar.is-low::-webkit-progress-value{background:linear-gradient(90deg,#d58337,#e5ae68)}
.quota-bar.is-exhausted::-webkit-progress-value{background:linear-gradient(90deg,#b54438,#d67a6d)}
.quota-bar::-moz-progress-bar{border-radius:999px;background:linear-gradient(90deg,#1b9a79,#5fb79d)}
.quota-bar.is-low::-moz-progress-bar{background:linear-gradient(90deg,#d58337,#e5ae68)}
.quota-bar.is-exhausted::-moz-progress-bar{background:linear-gradient(90deg,#b54438,#d67a6d)}
.quota-reset{font-size:11.5px;line-height:1.7;color:#3a4841}
.quota-reset strong{font-weight:700;color:#27362f}
.quota-copy{margin:0;font-size:11.2px;line-height:1.7;color:#807b70;overflow-wrap:anywhere}
.quota-copy.is-rule{color:#5d5a51}
.quota-more{margin-top:2px;padding-top:8px;border-top:1px dashed var(--line);font-size:11.2px;line-height:1.65;color:#777267}
.quota-more summary{cursor:pointer;font-size:11.3px;font-weight:700;color:#5b6b61}
.quota-more summary:focus-visible{outline:2px solid var(--brand);outline-offset:2px;border-radius:4px}
.quota-more-body{display:flex;flex-direction:column;gap:5px;margin-top:7px}
.quota-more-body p{margin:0;overflow-wrap:anywhere}
.quota-links{font-size:11px}
.quota-keys{padding-top:6px;border-top:1px dashed var(--line);line-height:1.65;color:#68645a;overflow-wrap:anywhere}
.quota-footnote{margin:14px 0 0;font-size:11.3px;line-height:1.7;color:#7d786d}
.quota-empty{margin:0;font-size:12px;color:var(--muted)}
.quota-toolbar .btn[disabled]{opacity:.55;cursor:not-allowed}
@media (max-width:700px){.runtime-panel,.quota-panel{padding:16px}.runtime-actions{align-items:stretch}.runtime-actions .btn{width:100%}.runtime-status{width:100%}.quota-toolbar .btn{width:100%}.quota-toolbar-note{width:100%}}
.page-foot{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px 18px;margin-top:28px;padding-top:16px;border-top:1px solid rgba(199,192,178,.6);font-size:11px;line-height:1.7;color:#8a867b}
/* Toasts */
.toast-region{position:fixed;right:22px;bottom:22px;z-index:50;display:flex;flex-direction:column;align-items:flex-end;gap:8px;max-width:min(360px,calc(100vw - 32px));pointer-events:none}
.toast{max-width:100%;padding:10px 13px;border:1px solid rgba(255,255,255,.12);border-radius:11px;background:#17211d;color:#f9f6ee;font-size:12.5px;line-height:1.6;box-shadow:0 16px 34px -16px rgba(0,0,0,.55);animation:toast-in .2s ease;overflow-wrap:anywhere}
.toast.error{background:#852f27;border-color:rgba(255,255,255,.14)}
@keyframes toast-in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
/* Responsive */
@media (max-width:920px){
  .hero{grid-template-columns:1fr;gap:24px;padding:30px 28px}
  .strategy-card{max-width:none}
  .login-frame{grid-template-columns:1fr;max-width:640px}
  .login-art{gap:18px;padding:28px 30px 30px}
  .login-art h1{margin-bottom:10px}
  .login-points{display:none}
  .login-card{padding:32px 30px 34px}
}
@media (max-width:640px){
  .topbar{padding:16px 14px 6px;gap:11px}
  .topbar-right{gap:6px}
  .version-pill{display:none}
  .btn-ghost{padding:7px 10px;font-size:12px}
  .shell{padding:6px 14px 28px}
  .hero{margin:12px 0 26px;padding:24px 20px;border-radius:21px}
  .hero h1{font-size:clamp(28px,8.2vw,38px)}
  .hero-lead{font-size:13px}
  .stats{gap:16px 22px;margin-top:22px}
  .stat strong{font-size:25px}
  .stat span{font-size:10.8px}
  .strategy-card{padding:18px}
  .section-head{margin-bottom:13px}
  .section-head h2{font-size:21px}
  .provider-card{padding:16px 15px;border-radius:16px}
  .provider-head{gap:12px}
  .provider-identity{flex-basis:100%;gap:10px}
  .drag-grip{margin-top:2px}
  .monogram{width:40px;height:40px;border-radius:12px;font-size:11px}
  .provider-controls{width:100%;justify-content:space-between;margin-left:0;gap:8px 10px;padding-left:28px}
  .toggles{gap:9px 11px}
  .switch{font-size:11.8px;gap:6px}
  .provider-body{margin-top:13px;padding-top:13px}
  .key-row{padding:7px 9px}
  .key-actions{margin-left:0;width:100%;justify-content:flex-end}
  .key-actions .link-btn{background:rgba(255,255,255,.55)}
  .add-key-form{gap:7px}
  .key-input{flex-basis:100%;height:40px}
  .btn-add{width:100%;height:40px}
  .footer-hint{flex-basis:100%}
  .run-test{width:100%;min-height:36px}
  .page-foot{font-size:10.5px}
  .login-shell{padding:14px}
  .login-frame{border-radius:21px}
  .login-art{padding:24px 22px}
  .login-art h1{font-size:26px}
  .login-card{padding:26px 22px 28px}
  .login-card h2{font-size:24px}
  .boot-card{padding:24px 20px}
}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{animation-duration:.01ms !important;animation-iteration-count:1 !important;scroll-behavior:auto !important;transition-duration:.01ms !important}
  .btn:hover,.icon-btn:hover:not(:disabled){transform:none}
}
</style>
</head>
<body>
<section id="boot-view" class="boot-shell" aria-busy="true">
  <div class="boot-card">
    <div class="boot-brand"><span class="brand brand-on-dark" aria-label="Smart3W"><span class="brand-mark" aria-hidden="true">3W</span><span class="brand-text"><strong>Smart3W</strong><span>Search Console</span></span></span></div>
    <div class="spinner" aria-hidden="true"></div>
    <p id="boot-text" class="boot-text">正在读取配置…</p>
    <p id="boot-error" class="boot-error" role="alert" hidden></p>
    <button id="boot-retry" class="btn btn-outline" type="button" hidden>重试</button>
  </div>
</section>
<section id="login-view" class="login-shell" hidden>
  <div class="login-frame">
    <div class="login-art">
      <div class="brand brand-on-dark" aria-label="Smart3W"><span class="brand-mark" aria-hidden="true">3W</span><span class="brand-text"><strong>Smart3W</strong><span>Search Console</span></span></div>
      <div>
        <p class="eyebrow">SMART3W CONTROL ROOM</p>
        <h1>把搜索的来源与成本，<br>握在自己手里。</h1>
        <p class="login-lead">调整搜索 API 的调用优先级，把免费来源放在前面；需要时再回退到增强 API。</p>
      </div>
      <ul class="login-points" aria-label="控制台功能">
        <li><span class="point-no">01</span><div><strong>排序与免费优先</strong><p>拖拽卡片调整调用顺序，一键标记免费来源，失败自动回退。</p></div></li>
        <li><span class="point-no">02</span><div><strong>逐密钥连通性测试</strong><p>真实调用一次搜索，查看延迟、结果数量与失败分类。</p></div></li>
        <li><span class="point-no">03</span><div><strong>密钥只在服务端</strong><p>管理台只显示掩码与指纹；API 响应永远不包含密钥明文。</p></div></li>
      </ul>
    </div>
    <div class="login-card">
      <p class="eyebrow dark">ADMIN ACCESS</p>
      <h2>登录管理台</h2>
      <p class="login-desc">输入服务端配置的访问 Token。它与 MCP 使用同一组 Bearer Token，但在这里只用于换取 HttpOnly 会话 Cookie。</p>
      <form id="login-form" novalidate autocomplete="off">
        <label class="login-field-label" for="login-token">访问 Token</label>
        <input id="login-token" class="login-input" name="token" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="输入 SMART3W_AUTH_TOKEN">
        <p class="field-hint">Token 不会写入页面或 localStorage。会话默认 12 小时有效，退出登录立即失效。</p>
        <p id="login-error" class="form-error" role="alert" hidden></p>
        <button id="login-submit" class="btn btn-primary btn-login" type="submit">进入控制台</button>
      </form>
      <p class="login-foot">Cookie 使用 HttpOnly 与 SameSite=Strict；写操作额外要求 X-Smart3W-UI 请求头。与 MCP 客户端共用 SMART3W_AUTH_TOKEN 环境变量。</p>
    </div>
  </div>
</section>
<div id="app-view" hidden>
  <header class="topbar">
    <div class="brand" aria-label="Smart3W"><span class="brand-mark" aria-hidden="true">3W</span><span class="brand-text"><strong>Smart3W</strong><span>Search API Console</span></span></div>
    <div class="topbar-right">
      <span id="version-pill" class="version-pill">v—</span>
      <button id="refresh-btn" class="btn btn-ghost" type="button">刷新配置</button>
      <button id="logout-btn" class="btn btn-ghost btn-logout" type="button">退出登录</button>
    </div>
  </header>
  <main class="shell">
    <div id="config-banner" class="banner banner-warning" role="alert" hidden></div>
    <div id="role-banner" class="banner banner-info" role="status" hidden></div>
    <section class="hero" aria-labelledby="hero-title">
      <div class="hero-copy">
        <p class="eyebrow">SEARCH ROUTING</p>
        <h1 id="hero-title">先免费，后增强。<br>把搜索 API 排成你的顺序。</h1>
        <p class="hero-lead">管理 Smart3W 的搜索来源：调整调用优先级、指定免费 API、启停任意 provider，并在保存后立即用于下一次搜索。</p>
        <div class="stats" aria-label="配置概览">
          <div class="stat"><strong id="stat-enabled">—</strong><span>已启用 provider</span></div>
          <div class="stat"><strong id="stat-free">—</strong><span>标记为免费</span></div>
          <div class="stat"><strong id="stat-keys">—</strong><span>已配置密钥</span></div>
        </div>
      </div>
      <div class="strategy-card">
        <div class="strategy-head"><span class="strategy-label">默认搜索策略</span><span id="strategy-source" class="mini-pill">—</span></div>
        <div class="select-wrap">
          <label class="sr-only" for="strategy-select">默认搜索策略</label>
          <select id="strategy-select" class="select"></select>
        </div>
        <p id="strategy-note" class="strategy-note"></p>
        <div class="strategy-foot"><span class="dot" aria-hidden="true"></span><span id="strategy-effective"></span></div>
      </div>
    </section>
    <section class="providers-section" aria-labelledby="providers-title">
      <div class="section-head">
        <div>
          <p class="eyebrow dark">PRIORITY &amp; KEYS</p>
          <h2 id="providers-title">Provider 调用顺序</h2>
          <p class="section-sub">拖拽卡片左侧手柄，或用 ↑ ↓ 调整优先级。免费模式下先尝试标记为免费的来源；停用或缺少密钥的 provider 会被自动跳过。</p>
        </div>
        <span id="order-chip" class="chip chip-order">—</span>
      </div>
      <div id="provider-list" class="provider-list" aria-live="off"></div>
    </section>
    <section class="runtime-section" aria-labelledby="runtime-title">
      <div class="section-head">
        <div>
          <p class="eyebrow dark">RUNTIME DEFAULTS</p>
          <h2 id="runtime-title">运行期设置</h2>
          <p class="section-sub">调整搜索条数、递归深度、超时与结果缓存的默认值；保存后立即用于后续 MCP 调用，无需重启。调用方显式传入的参数仍优先。</p>
        </div>
        <span id="runtime-chip" class="chip chip-order">—</span>
      </div>
      <form id="runtime-form" class="runtime-panel" autocomplete="off" novalidate>
        <p class="runtime-intro">这里只设置“省略参数时”的默认值及运行预算。改变 TTL 或容量会清空内存缓存，使新策略立即生效；环境变量与内置默认值仍作为底层回退。</p>
        <div id="runtime-fields" class="runtime-grid"></div>
        <div class="runtime-actions">
          <span id="runtime-status" class="runtime-status" role="status"></span>
          <button id="runtime-reset-btn" type="button" class="btn btn-outline btn-small">清除全部 WebUI 覆盖</button>
          <button id="runtime-save-btn" type="submit" class="btn btn-primary btn-small">保存运行期设置</button>
        </div>
      </form>
    </section>
    <section class="quota-section" aria-labelledby="quota-title">
      <div class="section-head">
        <div>
          <p class="eyebrow dark">SEARCH QUOTA</p>
          <h2 id="quota-title">搜索剩余额度</h2>
          <p class="section-sub">统一查看各来源的剩余额度：「实际」是服务商官方只读接口当前返回的余额、剩余额度或用量上限，以服务商实时返回和控制台为准；「测算」由 Smart3W 根据公开免费规则和本地确认成功的调用估算，不是服务商官方余额，多账号、其他客户端或计费差异都可能让实际剩余不同。</p>
        </div>
      </div>
      <div class="quota-panel">
        <div id="quota-banner" class="quota-banner" role="alert" hidden></div>
        <div class="quota-toolbar">
          <span id="quota-status" class="quota-toolbar-note" role="status" aria-live="polite">正在读取搜索额度…</span>
          <button id="quota-refresh-btn" type="button" class="btn btn-outline btn-small" title="只读刷新本地测算与官方额度，不发起搜索、不消耗搜索额度">刷新额度</button>
        </div>
        <div id="quota-list" class="quota-grid" aria-live="polite"></div>
        <p class="quota-footnote">刷新只会读取本地账本并只读查询官方额度接口，不会发起搜索或消耗搜索额度。官方实际值以服务商实时返回为准；测算只统计 Smart3W 确认成功的调用。</p>
      </div>
    </section>
    <section class="quota-section" aria-labelledby="cache-metrics-title">
      <div class="section-head">
        <div>
          <p class="eyebrow dark">CACHE &amp; ORIGIN OBSERVABILITY</p>
          <h2 id="cache-metrics-title">抓取缓存与回源指标</h2>
          <p class="section-sub">统计抓取请求的缓存命中、单飞共享、上游回源与 304 再验证比例，用于判断缓存收益和回源成本；仅包含计数，不记录 URL、正文或凭据。</p>
        </div>
      </div>
      <div class="quota-panel">
        <p id="cache-metrics-summary" class="panel-intro">正在读取抓取指标…</p>
        <div id="cache-metrics-grid" class="cache-metrics-grid" aria-live="polite"></div>
        <p id="cache-metrics-events" class="cache-metrics-events"></p>
        <p class="quota-toolbar-note">进程内比例由当前服务进程累计；启用持久共享缓存（SMART3W_FETCH_CACHE_FILE）后，磁盘查找/淘汰/损坏等计数由共享指标文件跨进程累计。刷新页面或当前离线状态不会自动重置。</p>
      </div>
    </section>
    <section class="quota-section" aria-labelledby="activity-title">
      <div class="section-head">
        <div>
          <p class="eyebrow dark">SEARCH ACTIVITY</p>
          <h2 id="activity-title">搜索活动轨迹</h2>
          <p class="section-sub">只读查看最近的搜索调用与引擎尝试，区分成功、无结果、失败与缓存命中；仅保留脱敏后的查询摘要、耗时与结果数，不记录正文或凭据。</p>
        </div>
      </div>
      <div class="quota-panel">
        <p id="activity-summary" class="panel-intro">正在读取搜索活动…</p>
        <div id="activity-grid" class="cache-metrics-grid" aria-live="polite"></div>
        <ul id="activity-list" class="activity-list" aria-live="polite"></ul>
        <p id="activity-events" class="cache-metrics-events"></p>
        <p class="quota-toolbar-note">活动轨迹保存在当前进程的有界环形缓冲中，重启后归零；设置 SMART3W_ACTIVITY_LOG 后可额外落盘脱敏摘要。此处仅展示只读快照，刷新页面或离线状态不会重置计数。</p>
      </div>
    </section>
    <footer class="page-foot">
      <span>Smart3W <span id="foot-version"></span> · 配置保存后即时生效</span>
      <span>API 密钥仅保存在服务端 · 界面只显示掩码与指纹</span>
    </footer>
  </main>
</div>
<div id="toast-region" class="toast-region" aria-live="polite" aria-atomic="false"></div>
<script nonce="__CSP_NONCE__">
(function () {
  'use strict';

  var BASE = window.location.pathname.replace(/\/+$/, '') || '/ui';
  var App = { data: null, busy: false, testing: {}, results: {}, drafts: {}, runtimeDrafts: {}, usage: null, quotaRequest: 0, quotaRefreshing: false, quotaError: "", dragName: null };

  var bootView = document.getElementById('boot-view');
  var bootSpinner = bootView.querySelector('.spinner');
  var bootText = document.getElementById('boot-text');
  var bootError = document.getElementById('boot-error');
  var bootRetry = document.getElementById('boot-retry');
  var loginView = document.getElementById('login-view');
  var loginForm = document.getElementById('login-form');
  var loginToken = document.getElementById('login-token');
  var loginError = document.getElementById('login-error');
  var loginSubmit = document.getElementById('login-submit');
  var appView = document.getElementById('app-view');
  var providerList = document.getElementById('provider-list');
  var strategySelect = document.getElementById('strategy-select');
  var refreshBtn = document.getElementById('refresh-btn');
  var logoutBtn = document.getElementById('logout-btn');
  var toastRegion = document.getElementById('toast-region');
  var runtimeForm = document.getElementById('runtime-form');
  var runtimeFields = document.getElementById('runtime-fields');
  var runtimeStatus = document.getElementById('runtime-status');
  var runtimeChip = document.getElementById('runtime-chip');
  var runtimeResetBtn = document.getElementById('runtime-reset-btn');
  var runtimeSaveBtn = document.getElementById('runtime-save-btn');
  var roleBanner = document.getElementById('role-banner');
  var quotaList = document.getElementById('quota-list');
  var quotaRefreshBtn = document.getElementById('quota-refresh-btn');
  var quotaStatus = document.getElementById('quota-status');
  var quotaBanner = document.getElementById('quota-banner');
  var cacheMetricsGrid = document.getElementById('cache-metrics-grid');
  var cacheMetricsSummary = document.getElementById('cache-metrics-summary');
  var cacheMetricsEvents = document.getElementById('cache-metrics-events');
  var activityGrid = document.getElementById('activity-grid');
  var activitySummary = document.getElementById('activity-summary');
  var activityList = document.getElementById('activity-list');
  var activityEvents = document.getElementById('activity-events');

  var ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) { return ESC_MAP[ch]; });
  }

  function safeClass(value) {
    return String(value == null ? '' : value).replace(/[^a-z0-9_-]/gi, '');
  }

  function canManageUi() {
    return !!(App.data && App.data.can_manage);
  }

  function showToast(message, kind) {
    var node = document.createElement('div');
    node.className = 'toast' + (kind === 'error' ? ' error' : '');
    node.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    node.textContent = String(message == null ? '' : message);
    toastRegion.appendChild(node);
    window.setTimeout(function () {
      if (node.parentNode) node.parentNode.removeChild(node);
    }, 3800);
  }

  function categoryLabel(category) {
    var labels = {
      ok: '调用成功',
      auth: '鉴权失败',
      rate_limit: '触发限流',
      quota: '额度或配额不足',
      timeout: '请求超时',
      network: '网络错误',
      server_error: '上游服务异常',
      client_error: '请求被上游拒绝',
      invalid_response: '响应解析失败',
      bot_wall: '被站点反爬拦截',
      provider_error: '上游返回失败',
      unknown: '调用失败'
    };
    return labels[category] || '调用失败';
  }

  async function api(path, options) {
    var opts = options || {};
    var headers = { 'Accept': 'application/json', 'X-Smart3W-UI': '1' };
    var init = { method: opts.method || 'GET', credentials: 'same-origin', headers: headers };
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    var response = await fetch(BASE + path, init);
    var data = null;
    try { data = await response.json(); } catch (ignore) { data = null; }
    if (!response.ok) {
      var error = new Error((data && data.message) || ('请求失败（HTTP ' + response.status + '）'));
      error.status = response.status;
      error.code = (data && data.error_code) || '';
      throw error;
    }
    return data || {};
  }

  function handleError(error) {
    if (error && error.status === 401) {
      showLogin(error.message || '会话已过期，请重新登录');
      return true;
    }
    showToast((error && error.message) || '请求失败', 'error');
    return false;
  }

  function showApp() {
    bootView.hidden = true;
    loginView.hidden = true;
    appView.hidden = false;
    loginError.hidden = true;
  }

  function showLogin(message) {
    clearQuota();
    bootView.hidden = true;
    appView.hidden = true;
    loginView.hidden = false;
    loginToken.value = '';
    loginToken.disabled = false;
    loginSubmit.disabled = false;
    loginSubmit.textContent = '进入控制台';
    loginError.textContent = message || '';
    loginError.hidden = !message;
    window.setTimeout(function () { try { loginToken.focus(); } catch (ignore) {} }, 30);
  }

  async function loadInitial(showBootScreen) {
    if (showBootScreen) {
      bootView.hidden = false;
      loginView.hidden = true;
      appView.hidden = true;
      bootSpinner.hidden = false;
      bootText.textContent = '正在读取配置…';
      bootError.hidden = true;
      bootRetry.hidden = true;
      bootView.setAttribute('aria-busy', 'true');
    }
    try {
      var data = await api('/api/state');
      App.data = data;
      App.busy = false;
      showApp();
      render();
    } catch (error) {
      if (error.status === 401) {
        showLogin();
        return;
      }
      if (showBootScreen) {
        bootSpinner.hidden = true;
        bootText.textContent = '暂时无法加载配置';
        bootError.textContent = error.message || '请求失败，请重试';
        bootError.hidden = false;
        bootRetry.hidden = false;
        bootView.setAttribute('aria-busy', 'false');
      } else {
        handleError(error);
      }
    }
  }

  function strategyNote(data) {
    var mode = data.strategy.mode;
    var envProvider = data.strategy.env_provider;
    if (mode === 'env') {
      return '当前跟随环境变量 SMART3W_SEARCH_PROVIDER（' + envProvider + '）。在 WebUI 选择其他策略即可覆盖；选择“跟随环境变量”会清除覆盖。';
    }
    if (mode === 'free') {
      return '先按下方调用顺序尝试所有标记为“免费”的来源；如果它们都不可用，再按 fallback / SMART3W_SEARCH_FALLBACKS 指定的顺序，最后按下方卡片顺序回退到其余已启用且配置完整的来源。';
    }
    if (mode === 'priority') {
      return '严格按下方卡片顺序选择第一个已启用且配置完整的来源；不可用的 provider 自动跳过。';
    }
    if (mode === 'auto') {
      return '按查询特征（站点、语言、时效、是否需要正文等）自动选择来源；停用和缺少密钥的 provider 仍会被跳过。';
    }
    if (mode === 'multi') {
      return '多源融合（均衡）：按当前可用来源顺序并发查询最多 3 个来源，合并去重并按来源共识与本地重排返回；共享等待预算见下方运行设置的“多源融合搜索预算”。与免费优先不同，已配置 API Key 的来源会使用认证档并可能消耗额度。';
    }
    if (mode === 'deep') {
      return '深度多源融合：按当前可用来源顺序并发查询最多 6 个来源，合并去重并按来源共识与本地重排返回；耗时与额度消耗通常高于均衡档，共享等待预算见下方运行设置。已配置 API Key 的来源会使用认证档并可能消耗额度。';
    }
    var label = mode;
    (data.providers || []).forEach(function (p) { if (p.name === mode) label = p.label; });
    return '优先使用 ' + label + ' 作为默认来源；若不可用，再按 fallback 配置与可用来源顺序回退。';
  }

  function renderStrategy(data) {
    var options = [{ value: 'env', label: '跟随环境变量（' + data.strategy.env_provider + '）' }];
    options.push({ value: 'free', label: '免费优先（free）' });
    options.push({ value: 'priority', label: '按卡片顺序（priority）' });
    options.push({ value: 'auto', label: '自动按查询选择（auto）' });
    options.push({ value: 'multi', label: '多源融合 · 均衡（multi，最多 3 个来源）' });
    options.push({ value: 'deep', label: '多源融合 · 深度（deep，最多 6 个来源）' });
    (data.providers || []).forEach(function (p) {
      options.push({ value: p.name, label: '仅优先 ' + p.label + '（' + p.name + '）' });
    });
    var selected = data.strategy.source === 'webui' ? data.strategy.mode : 'env';
    if (!options.some(function (o) { return o.value === selected; })) {
      options.push({ value: selected, label: '自定义（' + selected + '）' });
    }
    strategySelect.innerHTML = options.map(function (o) {
      return '<option value="' + esc(o.value) + '">' + esc(o.label) + '</option>';
    }).join('');
    strategySelect.value = selected;
    strategySelect.disabled = !data.can_manage;
    document.getElementById('strategy-source').textContent = data.strategy.source === 'webui' ? 'WebUI 覆盖' : '跟随环境变量';
    document.getElementById('strategy-note').textContent = strategyNote(data);
    var effective = '';
    if (data.strategy.source === 'webui') {
      var chosen = options.find(function (o) { return o.value === selected; });
      effective = 'WebUI 覆盖生效 · ' + (chosen ? chosen.label : selected);
    } else {
      effective = 'WebUI 未覆盖 · 环境变量当前值：' + data.strategy.env_provider;
    }
    document.getElementById('strategy-effective').textContent = effective;
  }

  function renderTestPanel(key, extraClass) {
    var cls = extraClass ? ' ' + extraClass : '';
    if (App.testing[key]) {
      return '<div class="test-result testing' + cls + '" role="status"><span class="result-icon" aria-hidden="true">…</span><div class="result-body"><div class="result-title">正在调用搜索 API…</div><div class="result-meta">真实发起一次小规模查询，请稍候。</div></div></div>';
    }
    var r = App.results[key];
    if (!r) return '';
    var ok = !!r.success;
    var title = ok ? '调用成功' : categoryLabel(r.category);
    var metaParts = [];
    var message = r.message || '';
    if (ok) {
      if (typeof r.latency_ms === 'number') metaParts.push(r.latency_ms + ' ms');
      if (typeof r.result_count === 'number') metaParts.push(r.result_count + ' 条结果');
      if (r.access_mode === 'anonymous') metaParts.push('匿名免 Key 档');
      else if (r.access_mode === 'authenticated') metaParts.push('认证 Key 档');
      if (r.fingerprint) metaParts.push('密钥指纹 ' + String(r.fingerprint).slice(0, 6));
      if (message === '调用成功') message = '';
    } else {
      if (r.error_code) metaParts.push(r.error_code);
      if (r.access_mode === 'anonymous') metaParts.push('匿名免 Key 档');
      else if (r.access_mode === 'authenticated') metaParts.push('认证 Key 档');
      if (r.status) metaParts.push('HTTP ' + r.status);
      if (typeof r.latency_ms === 'number' && r.latency_ms > 0) metaParts.push(r.latency_ms + ' ms');
    }
    return '<div class="test-result ' + (ok ? 'ok' : 'fail') + cls + '" role="status"><span class="result-icon" aria-hidden="true">' + (ok ? '✓' : '!') + '</span><div class="result-body"><div class="result-title">' + esc(title) + '</div>' + (metaParts.length ? '<div class="result-meta">' + esc(metaParts.join(' · ')) + '</div>' : '') + (message ? '<div class="result-message">' + esc(message) + '</div>' : '') + '</div></div>';
  }

  function renderKeyItem(p, k) {
    var resultKey = p.name + ':' + k.fingerprint;
    var testing = !!App.testing[resultKey];
    var ro = App.data && App.data.can_manage ? '' : ' disabled';
    var health = k.health || {};
    var healthChip = '<span class="chip chip-ready">就绪</span>';
    if (health.status === 'cooling') {
      var secs = Math.max(0, Math.round(Number(health.retry_after_seconds || 0)));
      healthChip = '<span class="chip chip-cooling">冷却中' + (secs > 0 ? ' · ' + secs + 's' : '') + '</span>';
    }
    var remove = (k.removable && !ro)
      ? '<button type="button" class="link-btn danger" data-action="delete-key" data-provider="' + esc(p.name) + '" data-fingerprint="' + esc(k.fingerprint) + '">移除</button>'
      : '';
    return '<div class="key-item"><div class="key-row"><code class="key-mask">' + esc(k.masked || '••••••••') + '</code><span class="key-source">' + esc(k.source_label || k.source || '') + '</span>' + healthChip + '<span class="key-actions"><button type="button" class="link-btn" data-action="test-key" data-provider="' + esc(p.name) + '" data-fingerprint="' + esc(k.fingerprint) + '"' + (testing || ro ? ' disabled' : '') + '>' + (testing ? '测试中…' : '测试此密钥') + '</button>' + remove + '</span></div>' + renderTestPanel(resultKey, 'compact') + '</div>';
  }

  function renderProviderBody(p, data) {
    var ro = data.can_manage ? '' : ' disabled';
    var inner = '';
    if (p.supports_keys) {
      var envNames = (p.key_envs || []).slice(0, 2).join(' / ') || '服务商标准环境变量';
      var multiName = (p.multi_key_envs || [])[0] || '';
      var empty = '';
      if (!p.keys || p.keys.length === 0) {
        if (p.keyless) {
          empty = '<div class="empty-keys"><strong>未配置 API Key，仍可使用匿名免 Key 档。</strong>匿名档有独立限流与冷却，失败不会借用或切换认证 Key；需要更高额度时再在下方保存到 WebUI，或设置环境变量 <code>' + esc(envNames) + '</code>' + (multiName ? '（也支持 <code>' + esc(multiName) + '</code> 配置多个密钥）' : '') + '。</div>';
        } else {
          empty = '<div class="empty-keys"><strong>尚未配置 API Key。</strong>可在下方保存到 WebUI，或设置环境变量 <code>' + esc(envNames) + '</code>' + (multiName ? '（也支持 <code>' + esc(multiName) + '</code> 配置多个密钥）' : '') + '。</div>';
        }
      }
      var keyHtml = (p.keys || []).map(function (k) { return renderKeyItem(p, k); }).join('');
      var draft = App.drafts[p.name] || '';
      var addForm = '<form class="add-key-form" data-provider="' + esc(p.name) + '" autocomplete="off" novalidate>' +
        '<label class="sr-only" for="key-input-' + safeClass(p.name) + '">添加 ' + esc(p.label) + ' API Key</label>' +
        '<input class="key-input" id="key-input-' + safeClass(p.name) + '" name="key" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="粘贴新的 ' + esc(p.label) + ' API Key" data-draft="' + esc(p.name) + '" value="' + esc(draft) + '"' + ro + '>' +
        '<button type="submit" class="btn btn-primary btn-small btn-add"' + ro + '>保存到 WebUI</button></form>';
      inner += '<div class="keys-head"><p class="keys-title">API Keys · ' + (p.keys || []).length + '</p><span class="keys-hint">环境变量中的密钥优先读取，且不能在 WebUI 中移除</span></div>' +
        empty + '<div class="key-list">' + keyHtml + '</div>' + addForm;
    } else {
      var sx = data.searxng || {};
      var sxValue = typeof sx.effective === 'string' ? sx.effective : '';
      var sxSource = { webui: 'WebUI 配置', env: '环境变量 SEARXNG_INSTANCE', default: '默认地址' }[sx.source] || '默认地址';
      var sxResetDisabled = sx.source === 'webui' && data.can_manage ? '' : ' disabled';
      inner += '<div class="searxng-config">' +
        '<div class="keys-head"><p class="keys-title">搜索实例地址</p><span class="keys-hint">保存后用于后续搜索、连通性测试与后台抓取，无需重启</span></div>' +
        '<div class="searxng-current"><span class="searxng-source">当前生效 · ' + esc(sxSource) + '</span><code>' + esc(sxValue) + '</code></div>' +
        '<form class="searxng-form" autocomplete="off" novalidate>' +
          '<label class="sr-only" for="searxng-instance-input">SearXNG 实例地址</label>' +
          '<input class="key-input" id="searxng-instance-input" name="url" type="url" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="http://127.0.0.1:8080 或 https://search.example.com" value="' + esc(sxValue) + '"' + ro + '>' +
          '<button type="submit" class="btn btn-primary btn-small"' + ro + '>保存地址</button>' +
          '<button type="button" class="btn btn-outline btn-small" data-action="reset-searxng"' + sxResetDisabled + '>恢复跟随环境变量</button>' +
        '</form>' +
        '<p class="searxng-note">无需 API Key。支持 http:// 或 https:// 基地址。WebUI 保存的地址优先于 <code>SEARXNG_INSTANCE</code>；取消保存后重新跟随环境变量，环境变量未设置时使用默认地址。</p>' +
      '</div>';
    }
    var testing = !!App.testing[p.name];
    var footerHint = p.supports_keys ? (p.keyless ? '连通性测试会真实调用一次搜索 API（query: OpenAI）。匿名档与认证档健康状态相互独立，不会跨档回退。' : '测试会真实调用一次搜索 API（query: OpenAI），结果会更新该密钥的健康状态。') : '测试会真实调用一次 SearXNG（query: OpenAI），不消耗第三方 API 配额。';
    var anonymousTest = '';
    if (p.keyless) {
      var anonymousTesting = !!App.testing[p.name + ':' + p.anonymous_fingerprint];
      anonymousTest = '<button type="button" class="btn btn-outline btn-small run-test" data-action="test-provider" data-provider="' + esc(p.name) + '" data-fingerprint="' + esc(p.anonymous_fingerprint) + '"' + (anonymousTesting || ro ? ' disabled' : '') + '>' + (anonymousTesting ? '测试中…' : '测试匿名免 Key 档') + '</button>';
    }
    inner += '<div class="provider-footer"><span class="footer-hint">' + footerHint + '</span><button type="button" class="btn btn-outline btn-small run-test" data-action="test-provider" data-provider="' + esc(p.name) + '"' + (testing || ro ? ' disabled' : '') + '>' + (testing ? '测试中…' : '测试连通性') + '</button>' + anonymousTest + '</div>';
    inner += renderTestPanel(p.name, '');
    if (p.keyless) inner += renderTestPanel(p.name + ':' + p.anonymous_fingerprint, '');
    return '<div class="provider-body">' + inner + '</div>';
  }

  function renderProvider(p, index, data) {
    var ro = data.can_manage ? '' : ' disabled';
    var chips = [];
    if (p.free) chips.push('<span class="chip chip-free">★ 免费来源</span>');
    if (!p.enabled) chips.push('<span class="chip chip-disabled">已停用</span>');
    if (!p.available) chips.push('<span class="chip chip-nokey">缺少 API Key</span>');
    if (p.keyless) chips.push('<span class="chip chip-ready">支持匿名免 Key</span>');
    var meta = '<span>接口：<code>' + esc(p.endpoint) + '</code></span>';
    if (p.docs_url) {
      meta += '<a class="docs-link" href="' + esc(p.docs_url) + '" target="_blank" rel="noopener noreferrer">官方文档 ↗</a>';
    }
    var enabledToggle = '<label class="switch"><input type="checkbox" data-change="enabled" data-provider="' + esc(p.name) + '" aria-label="启用 ' + esc(p.label) + '"' + (p.enabled ? ' checked' : '') + ro + '><span class="slider" aria-hidden="true"></span><span>启用</span></label>';
    var freeToggle = '<label class="switch free-switch"><input type="checkbox" data-change="free" data-provider="' + esc(p.name) + '" aria-label="将 ' + esc(p.label) + ' 标记为免费来源"' + (p.free ? ' checked' : '') + ro + '><span class="slider" aria-hidden="true"></span><span>免费</span></label>';
    var upDisabled = index === 0 || !data.can_manage ? ' disabled' : '';
    var downDisabled = index === data.providers.length - 1 || !data.can_manage ? ' disabled' : '';
    return '<article class="provider-card' + (p.enabled ? '' : ' is-disabled') + '" data-provider="' + esc(p.name) + '" aria-label="' + esc(p.label) + '，当前第 ' + (index + 1) + ' 位">' +
      '<div class="provider-head">' +
        '<div class="provider-identity">' +
          '<span class="drag-grip" draggable="' + (data.can_manage ? 'true' : 'false') + '" title="拖拽调整顺序" aria-hidden="true"></span>' +
          '<span class="monogram tone-' + safeClass(p.accent) + '" aria-hidden="true">' + esc(p.monogram) + '</span>' +
          '<div class="provider-info">' +
            '<div class="title-row"><span class="rank">#' + String(index + 1).padStart(2, '0') + '</span><h3>' + esc(p.label) + '</h3>' + chips.join('') + '</div>' +
            '<p class="provider-desc">' + esc(p.description) + '</p>' +
            '<div class="provider-meta">' + meta + '</div>' +
          '</div>' +
        '</div>' +
        '<div class="provider-controls">' +
          '<div class="toggles">' + enabledToggle + freeToggle + '</div>' +
          '<div class="order-btns">' +
            '<button type="button" class="icon-btn" data-action="move-up" data-provider="' + esc(p.name) + '" title="上移" aria-label="上移 ' + esc(p.label) + '"' + upDisabled + '>↑</button>' +
            '<button type="button" class="icon-btn" data-action="move-down" data-provider="' + esc(p.name) + '" title="下移" aria-label="下移 ' + esc(p.label) + '"' + downDisabled + '>↓</button>' +
          '</div>' +
        '</div>' +
      '</div>' +
      renderProviderBody(p, data) +
    '</article>';
  }

  function clearQuota() {
    // 配置、密钥或登录身份变化后，旧的额度结果立即失效；同时作废仍在途的旧刷新。
    App.quotaRequest += 1;
    App.usage = null;
    App.quotaRefreshing = false;
    App.quotaError = "";
    if (quotaList) quotaList.innerHTML = "";
    if (quotaBanner) {
      quotaBanner.hidden = true;
      quotaBanner.classList.remove('is-error');
      quotaBanner.textContent = '';
    }
    if (quotaStatus) quotaStatus.textContent = '登录后显示搜索额度。';
    if (quotaRefreshBtn) {
      quotaRefreshBtn.disabled = !canManageUi();
      quotaRefreshBtn.textContent = canManageUi() ? '刷新额度' : '只读账号';
    }
  }

  function quotaNumber(value) {
    if (value === null || value === undefined || value === '') return null;
    var number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function formatQuotaCount(value) {
    var number = quotaNumber(value);
    return number === null ? '—' : number.toLocaleString('en-US', { maximumFractionDigits: 6 });
  }

  function formatQuotaTime(value) {
    if (!value) return '—';
    var date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString('zh-CN', { hour12: false });
  }

  function renderCacheMetrics(metrics) {
    if (!cacheMetricsGrid) return;
    var m = metrics || {};
    var rates = m.rates || {};
    var events = m.events || {};
    var store = m.store || null;
    function count(value) { return typeof value === "number" && isFinite(value) ? value.toLocaleString("en-US") : "—"; }
    function rate(value) { return typeof value === "number" && isFinite(value) ? (value * 100).toFixed(1) + "%" : "—"; }
    var cards = [
      ["缓存总命中率", rate(rates.cache_hit_rate), "新鲜命中 " + rate(rates.fresh_hit_rate) + " · 304 再验证 " + rate(rates.revalidated_rate) + " · 单飞共享 " + rate(rates.coalesced_rate)],
      ["上游回源率", rate(rates.upstream_request_rate), "回源正文 " + rate(rates.origin_body_rate) + " · 上游请求 " + count(events.upstream_fetch)],
      ["304 再验证率", rate(rates.not_modified_rate), "304 " + count(events.not_modified_304) + " / 条件请求 " + count(events.conditional_request)],
      ["抓取请求", count(events.fetch_request), "内存命中 " + count(events.memory_hit) + " · 磁盘命中 " + count(events.disk_hit) + " · 单飞 " + count(events.coalesced)]
    ];
    if (store) {
      cards.push(["持久共享缓存", count(store.entries) + " 条", "上限 " + count(store.max_entries) + " 条 · 写入 " + count(store.stores) + " · 淘汰 " + count(store.evictions) + " · 锁超时 " + count(store.lock_timeouts)]);
      cards.push(["磁盘查找（7 天内可用）", count(store.lookup_hits) + " 次命中", "命中 " + count(store.lookup_hits) + " · 未命中 " + count(store.lookup_misses) + " · 过期查找 " + count(store.stale_lookups) + " · 损坏 " + count(store.corrupt_entries)]);
    } else {
      cards.push(["持久共享缓存", "未启用", m.store_error ? ("读取失败：" + String(m.store_error)) : "设置 SMART3W_FETCH_CACHE_FILE 后启用跨进程共享"]);
    }
    cacheMetricsGrid.innerHTML = cards.map(function (c) {
      return '<div class="cache-metric"><div class="cache-metric-label">' + esc(c[0]) + '</div><div class="cache-metric-value">' + esc(c[1]) + '</div><div class="cache-metric-detail">' + esc(c[2]) + '</div></div>';
    }).join("");
    var eventLine = Object.keys(events).sort().map(function (k) { return k + "=" + count(events[k]); }).join(" · ");
    if (cacheMetricsEvents) cacheMetricsEvents.textContent = eventLine ? ("进程事件：" + eventLine) : "";
    if (cacheMetricsSummary) cacheMetricsSummary.textContent = m.persistent_cache_enabled ? "持久共享缓存已启用：存储计数跨进程持久化；进程内请求指标在重启后归零。" : "当前使用进程内 TTLCache；启用 SMART3W_FETCH_CACHE_FILE 后可跨重启并在多 worker 间共享磁盘缓存。";
  }

  function renderActivity(activity) {
    if (!activityGrid || !activityList) return;
    var a = activity || {};
    var totals = a.totals || {};
    var statuses = totals.byStatus || {};
    var byProvider = totals.byProvider || {};
    function count(value) { return typeof value === "number" && isFinite(value) ? value.toLocaleString("en-US") : "0"; }
    var statusLabel = { ok: "成功", empty: "无结果", failed: "失败", cached: "缓存命中" };
    var statusText = function (s) { return statusLabel[s] || String(s || "未知"); };
    var cards = [
      ["搜索调用", count(totals.calls), "成功 " + count(statuses.ok) + " · 缓存命中 " + count(statuses.cached) + " · 无结果 " + count(statuses.empty) + " · 失败 " + count(statuses.failed)],
      ["引擎尝试", count(totals.engines), "按 provider 尝试次数累计，包含失败回退、融合并发与预算内补跑"],
      ["最近缓冲", count(a.storedCount) + " / " + count(a.capacity), "已淘汰 " + count(a.droppedCount) + " 条 · 当前" + (a.enabled === false ? "未启用记录" : "仅保留最近记录")]
    ];
    activityGrid.innerHTML = cards.map(function (c) {
      return '<div class="cache-metric"><div class="cache-metric-label">' + esc(c[0]) + '</div><div class="cache-metric-value">' + esc(c[1]) + '</div><div class="cache-metric-detail">' + esc(c[2]) + '</div></div>';
    }).join("");
    if (activitySummary) activitySummary.textContent = a.enabled === false ? "搜索活动记录当前已关闭。" : "最近 " + count((a.recent || []).length) + " 条调用/引擎事件（最新在前），统计自当前进程启动或上次重置起累计。";
    var providerKeys = Object.keys(byProvider).sort();
    if (activityEvents) activityEvents.textContent = providerKeys.length ? "按 provider 状态：" + providerKeys.map(function (k) {
      var row = byProvider[k] || {};
      return k + "（成功 " + count(row.ok) + " · 无结果 " + count(row.empty) + " · 失败 " + count(row.failed) + " · 缓存 " + count(row.cached) + "）";
    }).join(" · ") : "";
    var recent = (a.recent || []).slice().sort(function (x, y) { return (Number(y.timestamp) || 0) - (Number(x.timestamp) || 0); });
    if (!recent.length) {
      activityList.innerHTML = '<li class="activity-empty">暂无搜索活动。调用 smart3w_search 或发起任意搜索后，这里会出现脱敏摘要。</li>';
      return;
    }
    activityList.innerHTML = recent.map(function (item) {
      var r = item || {};
      var isEngine = r.kind === "engine";
      var status = String(r.status || "unknown");
      var name = isEngine ? ("引擎 " + String(r.name || r.provider || "未知")) : ("搜索调用" + (r.owner ? " · " + String(r.owner) : ""));
      var statusOut = statusText(status);
      var parts = [];
      if (typeof r.latencyMs === "number" && isFinite(r.latencyMs)) parts.push(Math.round(r.latencyMs) + " ms");
      if (typeof r.resultCount === "number" && isFinite(r.resultCount)) parts.push("结果 " + count(r.resultCount));
      if (isEngine && r.phase) parts.push("阶段 " + String(r.phase));
      if (r.category) parts.push(categoryLabel(String(r.category)));
      if (r.errorCode) parts.push(String(r.errorCode));
      if (r.cached === true) parts.push("cached");
      var meta = [formatQuotaTime(r.timestamp)].concat(parts).join(" · ");
      var query = !isEngine && r.queryPreview ? ('<div class="activity-meta">查询摘要：' + esc(String(r.queryPreview)) + '</div>') : "";
      return '<li class="activity-item" data-status="' + esc(status) + '"><div class="activity-head"><span class="activity-name">' + esc(name) + '</span><span class="activity-status">' + esc(statusOut) + '</span></div>' + query + '<div class="activity-meta">' + esc(meta) + '</div></li>';
    }).join("");
  }

  function quotaOfficialStateLabel(status) {
    return {
      ok: "已查询",
      partial: "部分可查",
      error: "查询失败",
      missing_key: "未配置",
      unsupported: "无实时值"
    }[status] || String(status || "未知状态");
  }

  function safeHttpUrl(value) {
    return (typeof value === 'string' && /^https?:\/\//i.test(value.trim())) ? value.trim() : "";
  }

  function buildQuotaRows(quota, usage) {
    // 同一 provider 只保留一行：官方实际结果优先，本地测算作为官方不可查时的数值来源。
    var localItems = quota && Array.isArray(quota.items) ? quota.items : [];
    var providers = usage && Array.isArray(usage.providers) ? usage.providers : [];
    var rows = [];
    var byKey = {};
    providers.forEach(function (official) {
      var key = String((official && official.provider) || '');
      if (!key || byKey[key]) return;
      var row = { key: key, label: official.label || key, official: official, local: null, order: rows.length };
      byKey[key] = row;
      rows.push(row);
    });
    localItems.forEach(function (local) {
      if (!local) return;
      var aliases = [local.key].concat(Array.isArray(local.providers) ? local.providers : []);
      var found = null;
      aliases.forEach(function (key) {
        if (!found && key && byKey[String(key)]) found = byKey[String(key)];
      });
      if (found) {
        if (!found.local) found.local = local;
        return;
      }
      var localKey = String(local.key || local.provider || ('local-' + rows.length));
      if (byKey[localKey]) return;
      var row = { key: localKey, label: local.label || localKey, official: null, local: local, order: rows.length };
      byKey[localKey] = row;
      rows.push(row);
    });
    function rowRank(row) {
      var official = row.official;
      if (official && (official.status === 'ok' || official.status === 'partial')) {
        return official.status === 'ok' && quotaNumber(official.remaining) !== null ? 0 : 1;
      }
      return row.local ? 2 : 3;
    }
    return rows.sort(function (a, b) { return rowRank(a) - rowRank(b) || a.order - b.order; });
  }

  function quotaOfficialDetails(official) {
    if (!official) return '';
    var body = '';
    if (official.quota_note) body += '<p><strong>官方额度口径：</strong>' + esc(official.quota_note) + '</p>';
    if (official.note) body += '<p>' + esc(official.note) + '</p>';
    var links = [];
    var docsUrl = safeHttpUrl(official.docs_url);
    var consoleUrl = safeHttpUrl(official.console_url);
    if (docsUrl) links.push('<a class="docs-link" href="' + esc(docsUrl) + '" target="_blank" rel="noopener noreferrer">官方文档 ↗</a>');
    if (consoleUrl) links.push('<a class="docs-link" href="' + esc(consoleUrl) + '" target="_blank" rel="noopener noreferrer">服务商控制台 ↗</a>');
    if (links.length) body += '<div class="quota-links">' + links.join(' · ') + '</div>';
    var keys = Array.isArray(official.keys) ? official.keys : [];
    if (keys.length) {
      body += '<div class="quota-keys">' + keys.map(function (key) {
        var bits = [key.source_label || key.source || '密钥', key.masked || '', quotaOfficialStateLabel(key.status), key.summary || ''];
        return '<div>' + esc(bits.filter(function (part) { return !!part; }).join(' · ')) + '</div>';
      }).join('') + '</div>';
    }
    if (!body) return '';
    return '<details class="quota-more"><summary>官方接口详情</summary><div class="quota-more-body">' + body + '</div></details>';
  }

  function renderActualQuotaCard(row) {
    var official = row.official;
    var status = String(official.status || 'error');
    var remaining = quotaNumber(official.remaining);
    var limit = quotaNumber(official.limit);
    var used = quotaNumber(official.used);
    var unit = official.unit ? String(official.unit) : '';
    var kind = String(official.kind || '');
    var label = row.label || official.label || row.key || '';
    var badge = '实际 · 官方查询';
    var suffix = '';
    var usedText = '';
    var progressHtml = '';
    var summaryHtml = '';
    if (status === 'partial') {
      badge = '实际 · 部分可查';
      suffix = '部分 Key 查询失败，未合并数值';
      usedText = '查看 Key 明细';
      if (official.summary) summaryHtml = '<p class="quota-copy">' + esc(official.summary) + '</p>';
    } else if (remaining !== null) {
      if (kind === 'account_balance') {
        suffix = (unit ? unit + ' ' : '') + '账户余额';
      } else {
        suffix = (unit ? unit + ' ' : '') + '剩余';
        if (limit !== null) suffix += ' / 上限 ' + formatQuotaCount(limit) + (unit ? ' ' + unit : '');
      }
      if (limit !== null && limit > 0) {
        var effectiveUsed = used !== null ? used : Math.max(0, limit - remaining);
        var pct = quotaNumber(official.percent_used);
        if (pct === null) pct = (effectiveUsed / limit) * 100;
        pct = Math.min(100, Math.max(0, pct));
        var fillClass = pct >= 100 ? ' is-exhausted' : (pct >= 80 ? ' is-low' : '');
        var barValue = Math.min(effectiveUsed, limit);
        progressHtml = '<progress class="quota-bar' + fillClass + '" max="' + esc(limit) + '" value="' + esc(barValue) + '" aria-label="' + esc(label + ' 官方已用比例') + '" aria-valuetext="' + esc('已用 ' + formatQuotaCount(effectiveUsed) + (unit ? ' ' + unit : '') + '，上限 ' + formatQuotaCount(limit) + (unit ? ' ' + unit : '')) + '"></progress>';
        usedText = '已用 ' + formatQuotaCount(effectiveUsed) + (unit ? ' ' + unit : '');
      } else if (used !== null) {
        usedText = '已用 ' + formatQuotaCount(used) + (unit ? ' ' + unit : '');
      }
    } else {
      suffix = '官方未返回可合并的单一数值';
      usedText = '请查看 Key 明细';
      if (official.summary) summaryHtml = '<p class="quota-copy">' + esc(official.summary) + '</p>';
    }
    var value = remaining !== null ? formatQuotaCount(remaining) : '—';
    var numbersHtml = '<div class="quota-numbers"><div class="quota-remain"><strong>' + esc(value) + '</strong><span>' + esc(suffix) + '</span></div>' + (usedText ? '<div class="quota-used">' + esc(usedText) + '</div>' : '') + '</div>';
    return '<article class="quota-card is-actual" data-quota-key="' + esc(row.key || '') + '" data-quota-source="actual">' +
      '<div class="quota-card-head"><h3 class="quota-card-title">' + esc(label) + '</h3><span class="quota-badge is-actual">' + esc(badge) + '</span></div>' +
      numbersHtml + progressHtml + summaryHtml + quotaOfficialDetails(official) + '</article>';
  }

  function renderEstimatedQuotaCard(row) {
    var local = row.local;
    var official = row.official;
    var usedNumber = quotaNumber(local.used);
    var remainingNumber = quotaNumber(local.remaining);
    var known = usedNumber !== null && remainingNumber !== null;
    var limit = quotaNumber(local.limit) || 0;
    var used = known ? usedNumber : 0;
    var remaining = known ? remainingNumber : 0;
    var over = known ? Math.max(0, quotaNumber(local.over_limit) || 0) : 0;
    var unit = String(local.unit || '次');
    var label = local.label || row.label || row.key || '';
    var pct = known && limit > 0 ? Math.min(100, Math.max(0, (used / limit) * 100)) : 0;
    var fillClass = pct >= 100 ? ' is-exhausted' : (pct >= 80 ? ' is-low' : '');
    var badgeText = known ? '测算 · 本地估算' : '测算 · 本地不可读';
    var badgeClass = known ? '' : ' is-muted';
    var numbersHtml = known
      ? '<div class="quota-numbers"><div class="quota-remain"><strong>' + esc(formatQuotaCount(remaining)) + '</strong><span>' + esc(unit + '估算剩余 / 上限 ' + formatQuotaCount(limit) + ' ' + unit) + '</span></div><div class="quota-used">' + esc('已用 ' + formatQuotaCount(used) + ' ' + unit + (over > 0 ? ' · 超出估算上限 ' + formatQuotaCount(over) + ' ' + unit : '')) + '</div></div>'
      : '<div class="quota-numbers"><div class="quota-remain"><strong>—</strong><span>本地用量未知</span></div><div class="quota-used">无法读取本地记录</div></div>';
    var barHtml = '';
    if (known && limit > 0) {
      barHtml = '<progress class="quota-bar' + fillClass + '" max="' + esc(limit) + '" value="' + esc(Math.min(used, limit)) + '" aria-label="' + esc(label + ' 估算已用比例') + '" aria-valuetext="' + esc('已用 ' + formatQuotaCount(used) + ' ' + unit + '，上限 ' + formatQuotaCount(limit) + ' ' + unit) + '"></progress>';
    }
    var resetHtml = '<div class="quota-reset"><strong>' + esc(local.reset_basis || '') + '</strong><br>下次重置：' + esc(local.next_reset_local || local.next_reset || '—') + '</div>';
    var notes = '';
    if (!known) notes += '<p class="quota-copy">本地账本不可读，无法计算已用与剩余次数。</p>';
    if (local.rule_note) notes += '<p class="quota-copy is-rule">' + esc(local.rule_note) + '</p>';
    if (local.estimate_note) notes += '<p class="quota-copy">' + esc(local.estimate_note) + '</p>';
    if (official && official.summary) notes += '<p class="quota-copy">官方接口：' + esc(official.summary) + '</p>';
    return '<article class="quota-card' + (known ? ' is-estimate' : ' is-estimate is-unknown') + '" data-quota-key="' + esc(local.key || row.key || '') + '" data-quota-source="estimate">' +
      '<div class="quota-card-head"><h3 class="quota-card-title">' + esc(label) + '</h3><span class="quota-badge' + badgeClass + '">' + esc(badgeText) + '</span></div>' +
      numbersHtml + barHtml + resetHtml + notes + quotaOfficialDetails(official) + '</article>';
  }

  function renderUnavailableQuotaCard(row) {
    var official = row.official || {};
    var status = String(official.status || 'error');
    var badgeClass = status === 'error' ? ' is-error' : ' is-muted';
    var badge = quotaOfficialStateLabel(status);
    var label = official.label || row.label || row.key || '';
    var summaryHtml = official.summary ? '<p class="quota-copy">' + esc(official.summary) + '</p>' : '';
    var usedText = status === 'missing_key' ? '未配置 API Key' : (status === 'error' ? '官方查询失败' : '无官方实时值');
    return '<article class="quota-card ' + (status === 'error' ? 'is-unknown' : 'is-unavailable') + '" data-quota-key="' + esc(row.key || '') + '" data-quota-source="unavailable">' +
      '<div class="quota-card-head"><h3 class="quota-card-title">' + esc(label) + '</h3><span class="quota-badge' + badgeClass + '">' + esc(badge) + '</span></div>' +
      '<div class="quota-numbers"><div class="quota-remain"><strong>—</strong><span>剩余额度未知</span></div><div class="quota-used">' + esc(usedText) + '</div></div>' +
      summaryHtml + quotaOfficialDetails(official) + '</article>';
  }

  function renderQuotaCard(row) {
    var official = row.official;
    if (official && (official.status === 'ok' || official.status === 'partial')) return renderActualQuotaCard(row);
    if (row.local) return renderEstimatedQuotaCard(row);
    return renderUnavailableQuotaCard(row);
  }

  function renderQuota() {
    if (!quotaList || !quotaStatus || !quotaBanner || !App.data) return;
    var quota = App.data.local_quota;
    var usage = App.usage;
    var canManage = !!App.data.can_manage;
    if (quota && quota.readable === false) {
      quotaBanner.hidden = false;
      quotaBanner.classList.add('is-error');
      quotaBanner.textContent = '本地用量账本无法读取，本地测算的已用与剩余次数暂时未知。' + (quota.error ? '（' + quota.error + '）' : '');
    } else {
      quotaBanner.hidden = true;
      quotaBanner.classList.remove('is-error');
      quotaBanner.textContent = '';
    }
    if (App.quotaRefreshing) {
      quotaStatus.textContent = '正在刷新额度：读取本地测算并只读查询官方实际剩余…';
    } else if (App.quotaError) {
      quotaStatus.textContent = App.quotaError;
    } else {
      var statusParts = [];
      if (usage) {
        statusParts.push('官方实际查询于 ' + formatQuotaTime(usage.checked_at));
        if (!Array.isArray(usage.providers) || !usage.providers.length) statusParts.push('未返回来源结果');
      }
      if (quota) statusParts.push('本地测算更新于 ' + formatQuotaTime(quota.generated_at));
      if (!usage) statusParts.push('官方实际尚未查询');
      if (!statusParts.length) statusParts.push('尚未读取搜索额度');
      quotaStatus.textContent = statusParts.join(' · ') + '（浏览器本地时间）' + (canManage ? '' : ' · 只读账号仅显示本地测算，官方额度刷新需要管理员 token');
    }
    if (quotaRefreshBtn && !App.quotaRefreshing) {
      quotaRefreshBtn.disabled = !canManage;
      quotaRefreshBtn.textContent = canManage ? '刷新额度' : '只读账号';
    }
    var rows = buildQuotaRows(quota, usage);
    quotaList.innerHTML = rows.length ? rows.map(renderQuotaCard).join('') : '<p class="quota-empty">暂无额度数据。</p>';
  }

  async function refreshQuota() {
    if (!App.data || App.quotaRefreshing || !canManageUi()) return;
    App.quotaRefreshing = true;
    App.quotaError = '';
    var requestId = ++App.quotaRequest;
    if (quotaRefreshBtn) {
      quotaRefreshBtn.disabled = true;
      quotaRefreshBtn.textContent = '刷新中…';
    }
    if (quotaStatus) quotaStatus.textContent = '正在刷新额度：读取本地测算并只读查询官方实际剩余…';
    try {
      var state = await api('/api/state');
      if (requestId !== App.quotaRequest || !App.data) return;
      App.data.local_quota = state.local_quota;
      renderQuota();
      var res = await api('/api/provider-usage/query', { method: 'POST', body: {} });
      if (requestId !== App.quotaRequest || !App.data) return;
      App.usage = res.usage;
      showToast('搜索额度已刷新（只读查询）');
    } catch (error) {
      if (requestId !== App.quotaRequest) return;
      if (!handleError(error)) {
        App.quotaError = '额度刷新失败：' + ((error && error.message) || '请稍后重试');
      }
    } finally {
      if (requestId === App.quotaRequest) {
        App.quotaRefreshing = false;
        if (quotaRefreshBtn) {
          quotaRefreshBtn.disabled = !canManageUi();
          quotaRefreshBtn.textContent = canManageUi() ? '刷新额度' : '只读账号';
        }
        renderQuota();
      }
    }
  }

  function renderRuntime(data) {
    var fields = (data.runtime && data.runtime.fields) || [];
    var groups = [];
    var byGroup = {};
    fields.forEach(function (f) {
      if (!Object.prototype.hasOwnProperty.call(byGroup, f.group)) { byGroup[f.group] = []; groups.push(f.group); }
      byGroup[f.group].push(f);
    });
    var overrides = fields.filter(function (f) { return f.override !== null && f.override !== undefined; }).length;
    if (!fields.length) {
      runtimeFields.innerHTML = '<p class="runtime-intro">暂无可用运行期设置。</p>';
      runtimeChip.textContent = "使用环境变量/内置默认";
      runtimeStatus.textContent = "暂无可用运行期设置";
      runtimeResetBtn.disabled = true;
      runtimeSaveBtn.disabled = true;
      return;
    }
    runtimeFields.innerHTML = groups.map(function (group) {
      var cards = byGroup[group].map(function (f) {
        var hasDraft = Object.prototype.hasOwnProperty.call(App.runtimeDrafts, f.key);
        var display = hasDraft ? App.runtimeDrafts[f.key] : String(f.value);
        var inherited = (f.override === null || f.override === undefined) && f.source === "webui";
        var source = inherited ? "继承 WebUI 抓取 TTL" : (f.source === "webui" ? "WebUI 覆盖" : (f.source === "env" ? "跟随环境变量" : "内置默认"));
        var cls = f.source === "webui" ? " is-webui" : "";
        var id = "runtime-" + safeClass(f.key);
        return '<div class="runtime-field"><div class="runtime-field-head"><label for="' + id + '">' + esc(f.label) + '</label><span class="runtime-source' + cls + '">' + esc(source) + '</span></div>' +
          '<div class="runtime-input-row"><input class="runtime-input" id="' + id + '" type="number" inputmode="numeric" step="1" min="' + esc(String(f.min)) + '" max="' + esc(String(f.max)) + '" value="' + esc(display) + '" data-runtime-key="' + esc(f.key) + '" aria-describedby="runtime-desc-' + safeClass(f.key) + '"' + (data.can_manage ? '' : ' disabled') + '><span class="runtime-unit">' + esc(f.unit) + '</span></div>' +
          '<p class="runtime-desc" id="runtime-desc-' + safeClass(f.key) + '">' + esc(f.description) + '</p>' +
          '<div class="runtime-meta">范围 ' + esc(String(f.min)) + '–' + esc(String(f.max)) + ' ' + esc(f.unit) + ' · 当前生效值 ' + esc(String(f.value)) + '</div></div>';
      }).join("");
      return '<div class="runtime-group"><h3 class="runtime-group-title">' + esc(group) + '</h3><div class="runtime-fields">' + cards + '</div></div>';
    }).join("");
    runtimeChip.textContent = overrides ? ("WebUI 覆盖 " + overrides + " 项") : "全部使用环境变量/内置默认";
    runtimeStatus.textContent = overrides ? ("已保存 " + overrides + " 项覆盖；其余字段跟随环境变量或默认值。") : "当前无 WebUI 覆盖，全部跟随环境变量/内置默认。";
    runtimeStatus.classList.toggle("has-override", !!overrides);
    runtimeResetBtn.disabled = !data.can_manage || !overrides || !!App.busy;
    runtimeSaveBtn.disabled = !data.can_manage || !!App.busy;
  }

  async function saveRuntimeSettings(ev) {
    if (ev) ev.preventDefault();
    if (!App.data || App.busy || !canManageUi()) return;
    var fields = (App.data.runtime && App.data.runtime.fields) || [];
    var byKey = {};
    fields.forEach(function (f) { byKey[f.key] = f; });
    var inputs = Array.prototype.slice.call(runtimeFields.querySelectorAll("input[data-runtime-key]"));
    var updates = {};
    var invalid = "";
    inputs.forEach(function (input) {
      if (invalid) return;
      var key = input.dataset.runtimeKey || "";
      var spec = byKey[key];
      if (!spec) return;
      var raw = String(input.value).trim();
      if (raw === "") { invalid = spec.label + " 不能为空"; return; }
      if (!/^-?[0-9]+$/.test(raw)) { invalid = spec.label + " 必须是整数"; return; }
      var num = Number(raw);
      if (!Number.isSafeInteger(num) || num < spec.min || num > spec.max) {
        invalid = spec.label + " 必须在 " + spec.min + "-" + spec.max + " " + spec.unit + " 之间";
        return;
      }
      if (num !== spec.value) updates[key] = num;
    });
    if (invalid) { showToast(invalid, "error"); return; }
    if (!Object.keys(updates).length) { showToast("没有修改需要保存"); return; }
    App.busy = true;
    try {
      var res = await api("/api/runtime-settings", { method: "POST", body: { updates: updates } });
      App.data = res.state;
      App.runtimeDrafts = {};
      App.busy = false;
      render();
      showToast("运行期设置已保存并立即生效");
    } catch (error) {
      App.busy = false;
      handleError(error);
      if (App.data) render();
    }
  }

  async function resetRuntimeSettings() {
    if (!App.data || App.busy || !canManageUi()) return;
    var fields = (App.data.runtime && App.data.runtime.fields) || [];
    var updates = {};
    fields.forEach(function (f) { if (f.override !== null && f.override !== undefined) updates[f.key] = null; });
    if (!Object.keys(updates).length) { showToast("当前没有 WebUI 覆盖需要清除"); return; }
    if (!window.confirm("确认清除全部 WebUI 运行期覆盖，恢复跟随环境变量与内置默认值？")) return;
    App.busy = true;
    try {
      var res = await api("/api/runtime-settings", { method: "POST", body: { updates: updates } });
      App.data = res.state;
      App.runtimeDrafts = {};
      App.busy = false;
      render();
      showToast("已清除 WebUI 覆盖并立即生效");
    } catch (error) {
      App.busy = false;
      handleError(error);
      if (App.data) render();
    }
  }

  function render() {
    var data = App.data;
    if (!data) return;
    var versionText = data.version ? 'v' + data.version : 'vdev';
    document.getElementById('version-pill').textContent = versionText;
    document.getElementById('foot-version').textContent = data.version ? 'v' + data.version : '';
    var banner = document.getElementById('config-banner');
    if (data.config_error) {
      banner.textContent = '读取配置失败，当前以默认值运行：' + data.config_error;
      banner.hidden = false;
    } else {
      banner.hidden = true;
      banner.textContent = '';
    }
    if (roleBanner) {
      if (data.can_manage) {
        roleBanner.hidden = true;
        roleBanner.textContent = '';
      } else {
        roleBanner.textContent = '当前为只读账号：可查看配置、指标与本地测算；修改全局配置、密钥、SearXNG 地址、连通性测试与官方额度查询需要管理员 token。';
        roleBanner.hidden = false;
      }
    }
    var providers = data.providers || [];
    var enabledCount = providers.filter(function (p) { return p.enabled; }).length;
    var freeCount = providers.filter(function (p) { return p.free; }).length;
    var keyCount = providers.reduce(function (total, p) { return total + (p.key_count || 0); }, 0);
    document.getElementById('stat-enabled').textContent = String(enabledCount);
    document.getElementById('stat-free').textContent = String(freeCount);
    document.getElementById('stat-keys').textContent = String(keyCount);
    document.getElementById('order-chip').textContent = data.order_source === 'webui' ? '调用顺序：已在 WebUI 自定义' : '调用顺序：默认顺序';
    renderStrategy(data);
    renderRuntime(data);
    renderQuota();
    renderCacheMetrics(data.cache_metrics);
    renderActivity(data.activity);
    providerList.innerHTML = providers.map(function (p, index) { return renderProvider(p, index, data); }).join('');
    bindDrag();
  }

  function clearDragMarks() {
    providerList.querySelectorAll('.provider-card').forEach(function (card) {
      card.classList.remove('drag-over-top', 'drag-over-bottom');
    });
  }

  function bindDrag() {
    providerList.querySelectorAll('.provider-card').forEach(function (card) {
      var grip = card.querySelector('.drag-grip');
      if (!grip) return;
      grip.addEventListener('dragstart', function (ev) {
        if (App.busy || !canManageUi()) { ev.preventDefault(); return; }
        App.dragName = card.dataset.provider || '';
        card.classList.add('is-dragging');
        if (ev.dataTransfer) {
          ev.dataTransfer.effectAllowed = 'move';
          try { ev.dataTransfer.setData('text/plain', App.dragName); } catch (ignore) {}
        }
      });
      grip.addEventListener('dragend', function () {
        card.classList.remove('is-dragging');
        clearDragMarks();
        App.dragName = null;
      });
      card.addEventListener('dragover', function (ev) {
        if (!canManageUi() || !App.dragName || card.dataset.provider === App.dragName) return;
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
        clearDragMarks();
        var rect = card.getBoundingClientRect();
        var after = ev.clientY > rect.top + rect.height / 2;
        card.classList.add(after ? 'drag-over-bottom' : 'drag-over-top');
      });
      card.addEventListener('dragleave', function (ev) {
        if (!card.contains(ev.relatedTarget)) {
          card.classList.remove('drag-over-top', 'drag-over-bottom');
        }
      });
      card.addEventListener('drop', function (ev) {
        ev.preventDefault();
        clearDragMarks();
        var source = App.dragName || (ev.dataTransfer ? ev.dataTransfer.getData('text/plain') : '');
        var target = card.dataset.provider || '';
        App.dragName = null;
        if (!source || source === target || App.busy || !canManageUi()) return;
        var rect = card.getBoundingClientRect();
        var after = ev.clientY > rect.top + rect.height / 2;
        moveRelative(source, target, after);
      });
    });
  }

  function moveRelative(source, target, after) {
    if (!App.data || App.busy || !canManageUi()) return;
    var names = App.data.order.slice();
    var from = names.indexOf(source);
    if (from < 0) return;
    names.splice(from, 1);
    var idx = names.indexOf(target);
    if (idx < 0) { render(); return; }
    if (after) idx += 1;
    names.splice(idx, 0, source);
    if (names.join('|') === App.data.order.join('|')) { render(); return; }
    saveOrder(names);
  }

  async function mutate(path, body, opts) {
    opts = opts || {};
    if (App.busy || !canManageUi()) return null;
    App.busy = true;
    try {
      var res = await api(path, { method: opts.method || 'POST', body: body });
      App.busy = false;
      App.data = res.state;
      clearQuota();
      if (opts.clearDraft) delete App.drafts[opts.clearDraft];
      if (opts.deleteResult) delete App.results[opts.deleteResult];
      render();
      if (opts.toast) showToast(opts.toast);
      return res;
    } catch (error) {
      App.busy = false;
      var redirected = handleError(error);
      if (!redirected && App.data) render();
      return null;
    }
  }

  function saveOrder(names) {
    return mutate('/api/order', { order: names }, { toast: '调用顺序已保存' });
  }

  async function refreshState(notify) {
    if (App.busy) return;
    refreshBtn.disabled = true;
    refreshBtn.textContent = '刷新中…';
    try {
      var data = await api('/api/state');
      App.data = data;
      clearQuota();
      render();
      if (notify) showToast('配置已刷新');
    } catch (error) {
      if (!handleError(error)) { /* toast already shown */ }
    } finally {
      refreshBtn.disabled = false;
      refreshBtn.textContent = '刷新配置';
    }
  }

  async function runTest(name, fingerprint) {
    var key = name + (fingerprint ? ':' + fingerprint : '');
    if (App.testing[key] || !App.data || !canManageUi()) return;
    App.testing[key] = true;
    delete App.results[key];
    render();
    try {
      var body = fingerprint ? { fingerprint: fingerprint } : {};
      var result = await api('/api/providers/' + encodeURIComponent(name) + '/test', { method: 'POST', body: body });
      App.testing[key] = false;
      App.results[key] = result;
      try {
        App.data = await api('/api/state');
      } catch (stateError) {
        if (stateError.status === 401) { handleError(stateError); return; }
      }
      render();
    } catch (error) {
      App.testing[key] = false;
      if (error.status === 401) { handleError(error); return; }
      App.results[key] = {
        success: false,
        category: 'unknown',
        error_code: error.code || 'REQUEST_FAILED',
        message: error.message || '测试请求失败',
        latency_ms: 0,
        result_count: 0,
        status: 0
      };
      render();
    }
  }

  async function saveSearxng(form) {
    if (!App.data || App.busy) return;
    var input = form.querySelector('input[name="url"]');
    var value = input ? input.value.trim() : '';
    if (!value) {
      showToast('请输入 SearXNG 实例地址', 'error');
      if (input) input.focus();
      return;
    }
    await mutate('/api/searxng-instance', { url: value }, { toast: 'SearXNG 实例地址已保存' });
  }

  async function resetSearxng() {
    if (!App.data || App.busy) return;
    await mutate('/api/searxng-instance', { url: null }, { toast: '已恢复跟随环境变量，未设置时使用默认地址' });
  }

  async function addKey(name) {
    if (!App.data || App.busy) return;
    var raw = String(App.drafts[name] || '').trim();
    if (!raw) {
      showToast('请输入 API Key', 'error');
      var forms = document.querySelectorAll('form.add-key-form');
      for (var i = 0; i < forms.length; i += 1) {
        if (forms[i].dataset.provider === name) {
          var input = forms[i].querySelector('.key-input');
          if (input) input.focus();
        }
      }
      return;
    }
    if (raw.length > 8192) { showToast('API Key 过长', 'error'); return; }
    await mutate('/api/providers/' + encodeURIComponent(name) + '/keys', { key: raw }, { toast: 'API Key 已保存到 WebUI', clearDraft: name });
  }

  async function deleteKey(name, fingerprint) {
    if (!App.data || App.busy) return;
    var p = (App.data.providers || []).find(function (item) { return item.name === name; });
    var k = p && (p.keys || []).find(function (item) { return item.fingerprint === fingerprint; });
    if (!k) { render(); return; }
    var ok = window.confirm('确认从 WebUI 移除 ' + p.label + ' 的密钥 ' + k.masked + '？环境变量中的密钥不受影响。');
    if (!ok) return;
    await mutate('/api/providers/' + encodeURIComponent(name) + '/keys/' + encodeURIComponent(fingerprint), undefined, {
      method: 'DELETE',
      toast: '已移除 WebUI 保存的密钥',
      deleteResult: name + ':' + fingerprint
    });
  }

  providerList.addEventListener('click', function (ev) {
    var btn = ev.target.closest('[data-action]');
    if (!btn || btn.disabled || !App.data) return;
    var action = btn.dataset.action;
    var name = btn.dataset.provider || '';
    if (action === 'reset-searxng') {
      resetSearxng();
      return;
    }
    if (!name) return;
    if (action === 'move-up' || action === 'move-down') {
      if (App.busy) return;
      var names = App.data.order.slice();
      var idx = names.indexOf(name);
      if (idx < 0) return;
      var next = action === 'move-up' ? idx - 1 : idx + 1;
      if (next < 0 || next >= names.length) return;
      names.splice(idx, 1);
      names.splice(next, 0, name);
      saveOrder(names);
    } else if (action === 'test-provider') {
      runTest(name, btn.dataset.fingerprint || '');
    } else if (action === 'test-key') {
      runTest(name, btn.dataset.fingerprint || '');
    } else if (action === 'delete-key') {
      deleteKey(name, btn.dataset.fingerprint || '');
    }
  });

  providerList.addEventListener('change', function (ev) {
    var input = ev.target.closest('input[data-change]');
    if (!input || !App.data) return;
    if (!canManageUi()) { render(); return; }
    if (App.busy) { render(); return; }
    var name = input.dataset.provider || '';
    var p = (App.data.providers || []).find(function (item) { return item.name === name; });
    if (!p) { render(); return; }
    if (input.dataset.change === 'enabled') {
      mutate('/api/providers/' + encodeURIComponent(name) + '/enabled', { enabled: !!input.checked }, {
        toast: (input.checked ? '已启用 ' : '已停用 ') + p.label
      });
    } else if (input.dataset.change === 'free') {
      var chosen = new Set(App.data.free.providers || []);
      if (input.checked) chosen.add(name); else chosen.delete(name);
      var providers = App.data.order.filter(function (item) { return chosen.has(item); });
      mutate('/api/free-providers', { providers: providers }, {
        toast: (input.checked ? '已标记为免费来源：' : '已取消免费标记：') + p.label
      });
    }
  });

  providerList.addEventListener('input', function (ev) {
    var input = ev.target.closest('input[data-draft]');
    if (!input) return;
    App.drafts[input.dataset.draft] = input.value;
  });

  providerList.addEventListener('submit', function (ev) {
    if (!canManageUi()) { ev.preventDefault(); render(); return; }
    var searxngForm = ev.target.closest('form.searxng-form');
    if (searxngForm) {
      ev.preventDefault();
      saveSearxng(searxngForm);
      return;
    }
    var form = ev.target.closest('form.add-key-form');
    if (!form) return;
    ev.preventDefault();
    var name = form.dataset.provider || '';
    if (!name) return;
    var input = form.querySelector('.key-input');
    if (input) App.drafts[name] = input.value;
    addKey(name);
  });

  strategySelect.addEventListener('change', function () {
    if (!App.data) return;
    if (!canManageUi()) { render(); return; }
    if (App.busy) { render(); return; }
    var value = strategySelect.value;
    mutate('/api/default-provider', { value: value }, {
      toast: value === 'env' ? '已恢复跟随环境变量' : '默认搜索策略已保存'
    });
  });

  runtimeForm.addEventListener("submit", saveRuntimeSettings);
  runtimeFields.addEventListener("input", function (ev) {
    var input = ev.target.closest("input[data-runtime-key]");
    if (!input) return;
    App.runtimeDrafts[input.dataset.runtimeKey || ""] = input.value;
  });
  runtimeResetBtn.addEventListener("click", resetRuntimeSettings);
  quotaRefreshBtn.addEventListener("click", refreshQuota);

  refreshBtn.addEventListener('click', function () { refreshState(true); });

  logoutBtn.addEventListener('click', async function () {
    if (logoutBtn.disabled) return;
    logoutBtn.disabled = true;
    logoutBtn.textContent = '退出中…';
    try {
      await api('/api/logout', { method: 'POST' });
    } catch (error) {
      if (error.status !== 401) {
        showToast(error.message || '退出失败，请重试', 'error');
        logoutBtn.disabled = false;
        logoutBtn.textContent = '退出登录';
        return;
      }
    }
    App.data = null;
    App.results = {};
    App.testing = {};
    App.drafts = {};
    clearQuota();
    logoutBtn.disabled = false;
    logoutBtn.textContent = '退出登录';
    showLogin();
  });

  loginForm.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    if (loginSubmit.disabled) return;
    var token = loginToken.value.trim();
    if (!token) {
      loginError.textContent = '请输入访问 Token';
      loginError.hidden = false;
      loginToken.focus();
      return;
    }
    loginError.hidden = true;
    loginSubmit.disabled = true;
    loginSubmit.textContent = '正在验证…';
    loginToken.disabled = true;
    try {
      await api('/api/login', { method: 'POST', body: { token: token } });
      loginToken.value = '';
      App.results = {};
      App.testing = {};
      App.drafts = {};
      clearQuota();
      await loadInitial(true);
    } catch (error) {
      loginToken.disabled = false;
      loginToken.focus();
      loginError.textContent = error.message || '登录失败，请重试';
      loginError.hidden = false;
    } finally {
      loginSubmit.disabled = false;
      loginSubmit.textContent = '进入控制台';
    }
  });

  bootRetry.addEventListener('click', function () { loadInitial(true); });

  loadInitial(true);
})();
</script>
</body>
</html>
"""
