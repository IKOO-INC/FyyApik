const menuToggle=document.getElementById('menuToggle'),sidebar=document.getElementById('sidebar'),overlay=document.getElementById('mobileOverlay');
const appShell=document.getElementById('appShell'),collapseToggle=document.getElementById('sidebarCollapse');
const sidebarStorageKey='fyyapik-sidebar-collapsed';
function setSidebarCollapsed(collapsed){if(!appShell||!collapseToggle)return;appShell.classList.toggle('sidebar-collapsed',collapsed);collapseToggle.setAttribute('aria-pressed',String(collapsed));collapseToggle.setAttribute('aria-label',collapsed?'Perluas sidebar':'Ciutkan sidebar');collapseToggle.title=collapsed?'Perluas sidebar':'Ciutkan sidebar';collapseToggle.innerHTML=collapsed?'<i class="fa-solid fa-angles-right"></i>':'<i class="fa-solid fa-angles-left"></i>';try{localStorage.setItem(sidebarStorageKey,String(collapsed))}catch(_){}}
try{if(window.matchMedia('(min-width: 992px)').matches&&localStorage.getItem(sidebarStorageKey)==='true')setSidebarCollapsed(true)}catch(_){}
collapseToggle?.addEventListener('click',()=>setSidebarCollapsed(!appShell.classList.contains('sidebar-collapsed')));
document.querySelectorAll('.group-title').forEach(button=>button.addEventListener('click',()=>{if(appShell?.classList.contains('sidebar-collapsed'))setSidebarCollapsed(false)}));
function closeMenu(){sidebar?.classList.remove('sidebar-open');overlay?.classList.remove('visible')}
menuToggle?.addEventListener('click',()=>{sidebar.classList.toggle('sidebar-open');overlay.classList.toggle('visible')});overlay?.addEventListener('click',closeMenu);
const input=document.getElementById('studentSearch'),results=document.getElementById('searchResults');
let studentRecords=window.studentData||[];
const money=n=>'Rp. '+Number(n||0).toLocaleString('id-ID');
function setText(id,text){const el=document.getElementById(id);if(el)el.textContent=text}
function fillStudent(s){
 if(!s)return;
 document.getElementById('emptyState').hidden=true;document.getElementById('studentDetail').hidden=false;
 setText('detailInitial',s.name.split(/\s+/).slice(0,2).map(x=>x[0]).join('').toUpperCase());setText('detailName',s.name);setText('detailId',s.id);setText('detailClass',s.class);
 setText('infoId',s.id);setText('infoBirth',s.birth);setText('infoEmail',s.email);setText('infoPhone',s.phone);setText('infoAddress',s.address);setText('infoMother',s.mother);
 setText('detailBalance',money(s.balance));setText('walletId',s.id);setText('dailyLimit',money(s.daily_limit));setText('dailySpent',money(s.daily_spent));setText('dailyRemaining',money(Math.max(0,s.daily_limit-s.daily_spent)));setText('weeklyLimit',money(s.weekly_limit));setText('weeklySpent',money(s.weekly_spent));setText('weeklyRemaining',money(Math.max(0,s.weekly_limit-s.weekly_spent)));
 const dp=document.getElementById('dailyProgress'),wp=document.getElementById('weeklyProgress');if(dp)dp.style.width=Math.min(100,(s.daily_spent/Math.max(s.daily_limit,1))*100)+'%';if(wp)wp.style.width=Math.min(100,(s.weekly_spent/Math.max(s.weekly_limit,1))*100)+'%';
 document.querySelectorAll('.student-option').forEach(b=>b.classList.toggle('chosen',b.dataset.id===s.id));if(input)input.value=s.name;results?.classList.remove('open');
}
window.selectStudent=id=>fillStudent(studentRecords.find(s=>s.id===id));
function renderResults(matches){if(!results)return;results.innerHTML='';if(!matches.length){results.innerHTML='<div class="no-results">Siswa tidak ditemukan. Coba nama atau nomor induk lain.</div>';}else{matches.forEach(s=>{const b=document.createElement('button');b.className='result-item';b.innerHTML=`<span class="student-initial">${s.name.slice(0,2)}</span><span><b></b><small></small></span>`;b.querySelector('b').textContent=s.name;b.querySelector('small').textContent=s.id+' · '+s.class;b.addEventListener('click',()=>fillStudent(s));results.appendChild(b)})}results.classList.add('open')}
input?.addEventListener('input',()=>{const q=input.value.trim().toLowerCase();if(!q){results.classList.remove('open');return}renderResults(studentRecords.filter(s=>s.name.toLowerCase().includes(q)||s.id.toLowerCase().includes(q)||s.class.toLowerCase().includes(q)).slice(0,8))});
input?.addEventListener('focus',()=>{if(input.value.trim())input.dispatchEvent(new Event('input'))});input?.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();const q=input.value.toLowerCase();const found=studentRecords.find(s=>s.name.toLowerCase().includes(q)||s.id.toLowerCase().includes(q));if(found)fillStudent(found)}});document.addEventListener('click',e=>{if(results&&!e.target.closest('.search-box'))results.classList.remove('open')});
window.showToast=message=>{let t=document.querySelector('.toast-message');if(!t){t=document.createElement('div');t.className='toast-message';document.body.appendChild(t)}t.textContent=message;t.classList.add('toast-show');clearTimeout(window.toastTimer);window.toastTimer=setTimeout(()=>t.classList.remove('toast-show'),2600)};
