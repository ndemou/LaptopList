"use strict";
const $=id=>document.getElementById(id);
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const button=(text,action,style="")=>`<button type="button" class="${style}" data-action="${action}">${esc(text)}</button>`;
const link=(text,path)=>`<a href="#${path}">${esc(text)}</a>`;
const opt=(values,selected)=>values.map(v=>`<option value="${esc(v)}"${v===selected?" selected":""}>${esc(v)}</option>`).join("");
const countryName={GR:"Greece",BG:"Bulgaria"};
const titles={laptops:"Laptops",people:"People",exchange:"Data exchange",bi:"Fleet BI",power:"Power user"};
const currentURL=new URL(location.href);
const requestedCountry=currentURL.searchParams.get("country")||localStorage.getItem("laptoplist.country");
const scope=Object.hasOwn(countryName,requestedCountry)?requestedCountry:"GR";
currentURL.searchParams.set("country",scope);
history.replaceState(null,"",currentURL);
localStorage.setItem("laptoplist.country",scope);
$("country-switch").value=scope;
function scoped(url){const u=new URL(url,location.origin);u.searchParams.set("country",scope);return u.pathname+u.search;}
let laptopStatuses=new Set(["AT_USER"]), reviewFilter="", markId=0, compareContext=null;
let db,view,kind,item,tab="",search="",pg=1,historyPage=1,logPage=1,renderId=0,localCompare=null,openedSaved=false,activePreview=null,commandRetry=null,formMode="";
async function api(url,body){
 const opts=body===undefined?{}:{method:"POST",headers:{"X-LaptopList":"1"},body:typeof body==="string"||body instanceof Blob?body:JSON.stringify(body)};
 const response=await fetch(scoped(url),opts), data=await response.json();
 if(!response.ok)throw Object.assign(new Error(data.error||"Request failed."),{verification:data.verification});
 return data;
}
function clearCommandError(){
 $("command").removeAttribute("aria-invalid");$("command").removeAttribute("aria-describedby");$("page-error").replaceChildren();
}
function message(text){clearCommandError();$("notice").textContent=text;}
function error(e,command=false){
 $("notice").textContent="";
 const target=$("dialog").open&&$("form-error")?$("form-error"):$("page-error");
 target.innerHTML='<span class="error-symbol" aria-hidden="true">!</span><div><strong>'+ (command?"Command error":"Error") +'</strong><div>'+esc(e.message)+'</div></div>';
 if(command){$("command").setAttribute("aria-invalid","true");$("command").setAttribute("aria-describedby",target.id);}
}
function pins(r,k){
 const notes=r.pins?.[k];
 return notes?.length?` <span class="info" tabindex="0" role="note" aria-label="${esc(notes.join("\n"))}">ⓘ<span class="tooltip" aria-hidden="true">${esc(notes.join("\n"))}</span></span>`:"";
}
function personLink(p){return link(p.name,"people/"+p.id);}
function assignmentLinks(p){
 const refs=p.laptops.map(laptopLink);
 if(p.outside_assignments)refs.push(esc(p.outside_assignments+" assigned outside this country"));
 return refs.join(" · ")||"—";
}
function laptopLink(a){return link(a.hostname,"laptops/"+a.id);}
function marked(r,keys,html){
 const findings=(r.findings||[]).filter(f=>f.fields.some(k=>keys.includes(k)));
 if(!findings.length)return html;
 const severe=findings.some(f=>f.level==="error"), label=severe?"Error":"Warning", id="finding-"+(++markId);
 const explanation=findings.map(f=>f.message).join("\n");
 return `<span class="field-mark ${severe?"severe":"caution"}" title="${esc(label+": "+explanation)}">${html} <button type="button" class="why" popovertarget="${id}" aria-label="${esc(label+": "+explanation)}">${severe?"!":"△"}</button></span><span id="${id}" class="finding-popup" popover><strong>${label}</strong> ${esc(explanation)}</span>`;
}
function cellValue(r,k,displayValue){
 let v=displayValue??r[k];
 if(k==="assignee"&&v){const p=db.people.find(p=>p.id===v);return marked(r,[k],p?personLink(p):esc(r.assignee_name||r.upn))+pins(r,k);}
 if(k==="country")v=countryName[v]||v;
 if(Array.isArray(v))v=v.join(", ");
 let html=esc(v||"—");
 if(k==="cpu"&&v&&v!==r.cpu)html=`<span title="${esc(r.cpu)}">${html}</span>`;
 if(k==="phone" && v && /^[+()\d .-]+$/.test(v) && /\d/.test(v))html=`<a href="tel:${esc(v.replace(/[ ().-]/g,""))}">${html}</a>`;
 if(k==="year"||k==="ram"){
  const hint=r.highlights?.[k];
  html=hint?`<span class="hardware-value ${esc(hint.band)}" title="${esc(hint.label)}">${html}<span class="visually-hidden"> (${esc(hint.label)})</span></span>`:`<span class="hardware-value">${html}</span>`;
 }
 return marked(r,[k],html)+pins(r,k);
}
function table(headers,rows,empty="No records to show."){
 return `<div class="scroll"><table><thead><tr>${headers.map(h=>`<th scope="col">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.length?rows.map(r=>`<tr>${r.map(c=>`<td>${c}</td>`).join("")}</tr>`).join(""):`<tr><td class="empty" colspan="${headers.length}">${esc(empty)}</td></tr>`}</tbody></table></div>`;
}
function pager(p,size,total,action){
 const pages=Math.max(1,Math.ceil(total/size));
 return `<div class="pager"><span>${total?`${(p-1)*size+1}–${Math.min(p*size,total)} of ${total}`:"0 records"}</span><div class="row"><button data-page="${action}" data-n="${p-1}" ${p<=1?"disabled":""}>Previous</button><button data-page="${action}" data-n="${p+1}" ${p>=pages?"disabled":""}>Next</button></div></div>`;
}
function parseRoute(){
 const [raw,id]=(location.hash.slice(1)||"laptops").split("/");
 view=({inventory:"laptops",build:"laptops",retirement:"laptops",reconcile:"exchange","review-workbook":"exchange"})[raw]||raw;
 if(!titles[view])view="laptops";
 kind=view==="people"?"person":"laptop";
 item=id&&["people","laptops"].includes(view)?db[view].find(r=>r.id===Number(id)):null;
}
async function refresh(){db=await api("/api/overview");localCompare=null;compareContext=null;await render();}
async function render(){
 const token=++renderId;
 parseRoute();
 $("title").textContent=item?(kind==="laptop"?item.hostname:item.name):titles[view];
 document.title=$("title").textContent+" · LaptopList";
 $("crumb").innerHTML=item?link(titles[view],view):"";
 document.querySelectorAll("nav a").forEach(a=>a.hash==="#"+view?a.setAttribute("aria-current","page"):a.removeAttribute("aria-current"));
 $("actions").innerHTML="";
 if(item){await card(token);return;}
 if(view==="laptops"||view==="people"){register();return;}
 if(view==="bi"){await biView(token);return;}
 if(view==="power"){await power(token);return;}
 exchange();
 if(location.hash==="#review-workbook"&&!openedSaved&&db.saved_workbook){openedSaved=true;await reviewSaved();}
}
function register(){
 $("actions").innerHTML=(view==="laptops"&&!db.laptops.length&&db.saved_workbook?button("Review LaptopList workbook","saved-workbook"):"")+button(view==="laptops"?"Add laptop":"Add person","create","primary");
 const isLaptop=view==="laptops",all=db[view];
 const filters=isLaptop?["",...db.states]:["","Needs laptop","Return due","Multiple laptops","Profile incomplete","Employee","Non-employee","Left"];
 const accepts=(r,k)=>!k||[r.status,r.employment,r.state,...(r.flags||[])].includes(k);
 const selected=k=>isLaptop?(k?laptopStatuses.has(k):db.states.every(s=>laptopStatuses.has(s))):k===tab;
 const visible=all.filter(r=>(!reviewFilter||r.findings.some(f=>f.level===reviewFilter))&&(isLaptop?laptopStatuses.has(r.status):accepts(r,tab))&&search.toLowerCase().trim().split(/\s+/).every(t=>
  [r.hostname,r.serial,r.model,r.year,r.cpu,r.cpu_class,r.ram,r.disk,r.name,r.first,r.last,r.upn,r.assignee_name,r.city,r.phone,...(r.emails||[])].join(" ").toLowerCase().includes(t)));
 const size=db.page_size;pg=Math.min(pg,Math.max(1,Math.ceil(visible.length/size)));
 const rows=visible.slice((pg-1)*size,pg*size).map(r=>isLaptop?
  [marked(r,["hostname"],laptopLink(r))+pins(r,"hostname"),cellValue(r,"year"),cellValue(r,"status"),cellValue(r,"assignee"),cellValue(r,"cpu",r.cpu_class),cellValue(r,"ram",r.ram_label),cellValue(r,"disk",r.disk_label),cellValue(r,"serial")]:
  [marked(r,["first","last"],personLink(r))+pins(r,"first")+pins(r,"last")+`<small>${cellValue(r,"upn")}</small>`,cellValue(r,"employment"),cellValue(r,"city"),cellValue(r,"phone"),cellValue(r,"state"),marked(r,["laptops"],assignmentLinks(r)),r.flags.map(f=>`<span class="mark">${esc(f)}</span>`).join(" ")]);
 $("view").innerHTML=`<div class="quick">${filters.map(k=>`<button data-tab="${esc(k)}" aria-pressed="${selected(k)}">${esc(k||"All")} <b>${all.filter(r=>accepts(r,k)).length}</b></button>`).join("")}</div>
 <div class="panel register ${isLaptop?"laptop-register":""}"><div class="bar"><input id="search" class="search" type="search" aria-label="Search ${view}" placeholder="${isLaptop?"Search hostname, serial, model or assignee":"Search name, UPN, email, phone or city"}" value="${esc(search)}"><label class="review-filter">Findings <select id="review-filter">${[["","All records"],["error","Errors ("+all.filter(r=>r.findings.some(f=>f.level==="error")).length+")"],["warning","Warnings ("+all.filter(r=>r.findings.some(f=>f.level==="warning")).length+")"]].map(([v,t])=>`<option value="${v}" ${v===reviewFilter?"selected":""}>${t}</option>`).join("")}</select></label></div>
 ${table(isLaptop?["Hostname","Year","Status","Assignee","CPU","RAM","Disk","Serial number"]:["Person","Employment","City","Contact phone","Company status","Laptops","Follow-up"],rows,isLaptop&&!laptopStatuses.size?"Select a status to show laptops.":"No matching "+view+".")}${isLaptop&&!visible.length&&laptopStatuses.size<db.states.length?`<p class="search-all">${button("Search all statuses in "+countryName[scope],"all-statuses")}</p>`:""}${pager(pg,size,visible.length,"list")}</div>`;
}
function facts(keys){return `<dl class="facts">${keys.map(k=>`<div><dt>${esc(db.labels[k])}</dt><dd>${cellValue(item,k)}</dd></div>`).join("")}</dl>`;}
async function card(token){
 const laptop=kind==="laptop";
 $("actions").innerHTML=button("Add comment","comment")+(laptop?button("Change status or assignee","lifecycle","primary"):
 item.ad_managed?button("Update from AD CSV","employees","primary"):button("Change company status","lifecycle","primary"));
 $("view").innerHTML=`${item.findings.length?`<section class="record-findings" aria-label="Record findings"><ul>${item.findings.map(f=>`<li class="${f.level}"><strong>${f.level==="error"?"Error":"Warning"}</strong> ${esc(f.message)}</li>`).join("")}</ul></section>`:""}<section aria-label="Overview" class="panel">${facts(laptop?["status","assignee","location","country"]:["employment","state","upn","city"])}</section>
 <div class="section-head"><h2>${laptop?"Hardware and identity":"Person details"}</h2>${button(laptop?"Edit laptop details":"Edit person details","edit","mini")}</div>
 <section class="panel">${facts(laptop?["hostname","serial",...db.hardware,"wifi","issues"]:["first","last","emails","phone"])}</section>
 ${!laptop?`<div class="section-head"><h2>Assigned laptops</h2></div><div class="panel facts">${item.laptops.length||item.outside_assignments?marked(item,["laptops"],assignmentLinks(item)):marked(item,["laptops"],"No assigned laptops.")}</div>`:""}
 <div class="section-head"><h2>History</h2></div><div class="panel" id="history">Loading history…</div>`;
 const data=await api(`/api/history?kind=${kind}&id=${item.id}&page=${historyPage}`);
 if(token!==renderId)return;
 $("history").innerHTML=`<ul class="timeline">${data.rows.map(r=>`<li><small>${esc(r.time)} · ${esc(r.actor)}</small><p>${esc(r.message)}</p></li>`).join("")||'<li class="sub">No history yet.</li>'}</ul>${pager(data.page,data.size,data.total,"history")}`;
}
function modal(title,body){
 $("dialog-body").innerHTML=`<div class="modal-head"><h2 id="modal-title">${esc(title)} <small>${countryName[scope]}</small></h2>${button("×","close")}</div><div id="form-error" class="error" role="alert"></div>${body}`;
 if(!$("dialog").open)$("dialog").showModal();
 $("dialog-body").querySelector('[data-action="close"]').setAttribute("aria-label","Close dialog");
}
function field(name,value,opts){
 const label=db.labels[name]||({note:"Additional comment",text:"Short comment",field:"Attach to field",source:"Export source",scope:"Country covered"})[name]||name;
 const content=opts?`<select name="${name}">${opt(opts,value)}</select>`:name==="assignee"?`<input name="assignee" list="accounts" value="${esc(value)}" placeholder="Search name or UPN"><datalist id="accounts">${db.people.map(p=>`<option value="${esc(p.upn)}">${esc(p.name)} · ${esc(p.city||p.country)}</option>`).join("")}</datalist>`:
 ["text","note","issues"].includes(name)?`<textarea name="${name}" rows="2">${esc(value)}</textarea>`:`<input name="${name}" type="${name==="phone"?"tel":"text"}" value="${esc(value)}"${name==="emails"?' placeholder="Separate addresses with semicolons"':""}>`;
 const relevant=formMode!=="create"&&item?item.findings.filter(f=>f.fields.includes(name)):[];
 const severity=relevant.some(f=>f.level==="error")?"severe":relevant.length?"caution":"";
 const hint=relevant.length?`<small class="edit-hint">${esc(relevant.map(f=>f.message).join(" "))}</small>`:"";
 const suggested=formMode==="create"&&kind==="laptop"&&value&&Object.hasOwn(db.defaults,name);
 return `<label class="field ${severity}${suggested?" suggested":""}">${esc(label)}${suggested?'<small>From your last laptop</small>':""}${content}${hint}</label>`;
}
function editor(mode){
 formMode=mode;const laptop=kind==="laptop",create=mode==="create";
 const r=create?(laptop?{...db.defaults,status:db.first_status,country:scope}:{state:db.person_states[0]}):item;
 let title,body;
 const inputs=keys=>keys.map(k=>field(k,k==="assignee"?r.upn||"":k==="emails"?(r[k]||[]).join("; "):r[k]||"",
  k==="status"?db.states:k==="city"?["",...Object.values(db.cities).flat()]:k==="state"?db.person_states:null)).join("");
 if(mode==="comment"){
  title="Add comment";const keys=laptop?["hostname","serial","country","status","assignee","location",...db.hardware,"wifi","issues"]:["first","last","upn","city","emails","phone","employment","state"];
  body=`<label class="field">Attach to<select name="field"><option value="">Whole record</option>${keys.map(k=>`<option value="${k}">${esc(db.labels[k])}</option>`).join("")}</select></label>${field("text","")}`;
 }else if(mode==="lifecycle"){
  title=laptop?"Change status or assignee":"Change company status";body=`<div class="formgrid">${inputs(laptop?["status","assignee","location"]:["state"])}</div>${field("note","")}`;
 }else if(laptop){
  title=create?"Add laptop":"Edit laptop details";
  body=`<div class="formgrid">${inputs(["hostname","serial",...(create?["status","assignee","location"]:[])])}</div><h3 class="form-section">Hardware</h3><div class="formgrid">${inputs([...db.hardware,"wifi","issues"])}</div>${field("note","")}`;
 }else{
  title=create?"Add non-employee":"Edit person details";
  const allowed=create?db.person_fields:r.profile_fields;
  body=`<div class="formgrid">${inputs(allowed)}</div>${!create&&r.classification_choices.length?field("employment",r.employment,r.classification_choices):""}${create?'<p class="sub">Import full employees from the AD employee CSV.</p>':""}${field("note","")}`;
 }
 modal(title,`<form id="edit-form">${body}<div class="footer">${button("Cancel","close")}<button class="primary">Save</button></div></form>`);
}
async function run(payload,fromConsole=false){
 try{
  const result=await api("/api/commands",payload);
  $("dialog").close();if(fromConsole)$("command").value="";
  if(formMode==="create"&&!fromConsole&&result.results[0]?.id){location.hash=view+"/"+result.results[0].id;}
  formMode="";commandRetry=null;activePreview=null;await refresh();
  message(result.results.length===1?"Command applied.":`${result.results.length} commands applied.`);
 }catch(e){
  if(e.verification&&!fromConsole&&/^(laptop|person)\./.test(payload?.type)){
   const v=e.verification, key=v.acknowledge?"acknowledge":"also_holds";
   commandRetry={...payload,data:{...payload.data,[key]:v[key]}};
   $("edit-form").hidden=true;
   $("review-action")?.remove();
   $("edit-form").insertAdjacentHTML("afterend",`<section id="review-action" class="confirm-panel"><h3>${v.acknowledge?"Confirm change":"Verify additional laptop"}</h3><p>${esc(e.message)}</p><div class="footer">${button("Back to edit","back-to-edit")}${button("Confirm and save","verify","primary")}</div></section>`);
   $("review-action").querySelector("button").focus();
  }else if(e.verification&&fromConsole){
   error(new Error(e.message+" After verifying, add this property to the command data: "+JSON.stringify(e.verification.acknowledge?{acknowledge:e.verification.acknowledge}:{also_holds:e.verification.also_holds})),true);
  }else throw e;
 }
}
function editPayload(form){
 const values=Object.fromEntries(new FormData(form));
 if("emails" in values)values.emails=values.emails.split(/[;,]/).map(s=>s.trim()).filter(Boolean);
 if(formMode==="comment")return {type:"comment.add",data:{...values,kind,target:item.id,revision:item.revision}};
 if(formMode!=="create"){
  for(const k of Object.keys(values)){
   const old=k==="assignee"?item.upn:item[k];
   if(JSON.stringify(values[k])===JSON.stringify(old)||k==="note"&&!values[k])delete values[k];
  }
  values.target=item.id;values.revision=item.revision;
 }
 return {type:kind+"."+(formMode==="create"?"create":"update"),data:values};
}
function exchange(){
 const rows=[
  ["AD employee roster","Update full employees from a directory CSV, or review departures in a complete roster.",button("Import AD CSV","employees","primary")],
  ["Laptops","Import the original LaptopList workbook or edit a downloaded inventory file.",'<a class="button" href="/api/inventory.csv" download>Export laptops</a> '+button("Import laptops","inventory")+(db.saved_workbook?" "+button("Review saved workbook","saved-workbook"):"")],
  ["People","Export profiles or import manually maintained people.",'<a class="button" href="/api/people.csv" download>Export people</a> '+button("Import people","manual")],
  ["Compare device exports","Compare AD computers, Intune or ServiceNow with current assignments.",button("Compare file","compare")],
  ["Workspace","Download laptops, people, history and the command log together.",'<a class="button" href="/api/workbook.xlsx" download>Export workbook</a> <a class="button" href="/api/backup" download>Back up SQLite</a> '+(db.can_restore?button("Restore backup","restore"):"")]
 ];
 $("view").innerHTML=rows.map(([t,h,actions])=>`<section class="exchange-row"><div><h2>${t}</h2><p class="sub">${h}</p></div><div class="row">${actions}</div></section>`).join("")+'<div id="comparison"></div>';
 document.querySelectorAll('#view a[download]').forEach(a=>a.href=scoped(a.getAttribute("href")));
 if(localCompare)comparison();
}
function attachComparison(){
 const records=new Map(db.laptops.map(r=>[r.id,r]));
 for(const r of records.values())r.findings=r.findings.filter(f=>f.code!=="comparison");
 for(const row of localCompare||[])for(const id of row.ids||[]){
  const r=records.get(id);
  if(r)r.findings.push(...row.findings.map(f=>({...f,message:f.message+" · "+compareContext})));
 }
}
function comparison(){
 const filtered=localCompare.filter(x=>!tab||x.finding!=="Matched"),size=db.page_size;pg=Math.min(pg,Math.max(1,Math.ceil(filtered.length/size)));
 $("comparison").innerHTML=`<div class="section-head"><div><h2>Comparison results</h2><p class="sub">${esc(compareContext)}</p></div><div class="row">${button(tab?"Show all":"Show exceptions","exceptions")}${button("Download CSV","csv")}${button("Dismiss","dismiss")}</div></div><div class="panel">${table(["Finding","Export hostname","Export serial","Export user","Inventory hostname","Inventory assignee"],filtered.slice((pg-1)*size,pg*size).map(r=>["finding","hostname","serial","user","inventory","assignee"].map(k=>marked(r,[({inventory:"hostname",user:"assignee",finding:"status"})[k]||k],esc(r[k]||"—")))))}${pager(pg,size,filtered.length,"comparison")}</div>`;
}
function fileForm(mode){
 formMode=mode;activePreview=null;
 const help={employees:"Include UserPrincipalName, GivenName and Surname. Optional columns include Enabled, DistinguishedName, City, mail and proxyAddresses.",inventory:"Select the original LaptopList workbook or an inventory CSV or XLSX.",people:"Use the People export headers. New manually maintained records are non-employees.",compare:"Select a device export with a hostname or serial number. For files without a country column, use an export for the active country.",restore:"Choose a backup from this version of LaptopList. Review the counts before replacing records for the active country."};
 modal(({employees:"Import AD employee CSV",inventory:"Import laptops",people:"Import people",compare:"Compare device export",restore:"Restore workspace"})[mode],
 `<p class="sub">${help[mode]}</p><form id="file-form">${mode==="compare"?field("source","ServiceNow",["ServiceNow","Intune","AD computers","Repair tickets"]):""}

 ${mode==="compare"?'<label class="field">Export date (if known)<input type="date" name="export-date"></label>':""}<label class="field">File<input type="file" id="file" required accept="${mode==="restore"?".sqlite3,.db":mode==="employees"?".csv":".csv,.tsv,.xlsx"}"></label>
 ${mode==="employees"?'<label class="checks"><span><input type="checkbox" name="complete"> This is the complete employee roster for the selected country scope. Mark missing employees as Left.</span></label>':""}
 <div class="footer"><button class="primary">${mode==="compare"?"Compare":"Preview"}</button></div></form><div id="preview"></div>`);
}
async function reviewSaved(){
 formMode="inventory";modal("Review saved LaptopList workbook",'<div id="preview">Reading the workbook…</div>');
 showPreview(await api("/api/preview?mode=inventory&saved=1",{}),true);
}
function showPreview(data,saved=false){
 activePreview=data;
 const changes=data.changes||[];
 const labels={"person.create":"People to add","person.update":"People to update","laptop.create":"Laptops to add","laptop.update":"Laptops to update"};
 const leaving=changes.filter(c=>c.type==="person.update"&&c.data.state==="Left").map(c=>db.people.find(p=>p.id===c.data.target)?.upn||c.data.target);
 $("preview").innerHTML=`<h3 class="form-section">Review changes</h3><p>${Object.entries(data.counts).map(([k,v])=>`${esc(labels[k]||k)} · ${v}`).join(" &nbsp; ")||"No changes"}</p>
 ${data.review?.length?`<details open><summary>${data.review.length} row(s) require review</summary><ul>${data.review.map(r=>`<li>${esc(r)}</li>`).join("")}</ul></details>`:""}
 ${leaving.length?`<p><strong>People marked Left</strong> · ${esc(leaving.join(", "))}</p>`:""}
 ${changes.length?`<details><summary>View ${changes.length} proposed commands</summary><pre>${esc(changes.map(c=>JSON.stringify(c)).join("\n"))}</pre></details>`:""}
 <div class="checks">${data.checks.map((v,i)=>`<label><input type="checkbox" data-verify="${i}"> ${v.acknowledge?esc(v.subject+" · "+v.messages.join(" ")):`I verified ${esc(v.hostname)} for ${esc(v.upn)}, who already holds ${esc(v.also_holds.join(", "))}.`}</label>`).join("")}</div>
 <div class="footer">${saved?button("Refresh saved workbook","saved-workbook"):""}${button("Cancel","close")}${button(formMode==="restore"?"Restore selected country":"Apply import","apply","primary")}</div>`;
}
async function fileSubmit(form){
 const file=$("file").files[0];if(!file)return;
 const q=new URLSearchParams(new FormData(form));q.set("name",file.name);q.set("mode",formMode);if(q.has("complete"))q.set("complete","1");
 if(formMode==="compare"){
  localCompare=await api("/api/compare?"+q,file);compareContext=q.get("source")+" · "+file.name+" · "+(q.get("export-date")||"Export date unknown");attachComparison();$("dialog").close();pg=1;tab="";exchange();return;
 }
 showPreview(await api("/api/preview?"+q,file));
}

let biRevision=0,forecastSeq=0,forecastTimer;
const euros=new Intl.NumberFormat("en-IE",{style:"currency",currency:"EUR",minimumFractionDigits:0,maximumFractionDigits:2});
function forecast(data){
 return `<div class="bi-stock"><strong>${data.fresh}</strong><span>fresh laptops available</span></div>
 ${table(["Replace laptops aged","Laptops in band","To buy","Estimated cost"],data.scenarios.map(s=>[s.age+" years or older",s.replace,s.buy,`<strong>${euros.format(s.cost_cents/100)}</strong>`]))}`;
}
async function biView(token){
 const data=await api("/api/bi");
 if(token!==renderId)return;
 biRevision=data.revision;
 const keys=["total","AT_USER","IN_SERVICE","FREE","clear"];
 const counts=r=>keys.map(k=>`<td>${r[k]}</td>`).join("");
 $("view").innerHTML=`<div class="bi-source"><strong>${countryName[scope]}</strong><span>${esc(data.source)} · ${data.year}</span></div>
 <div class="bi-layout"><section><div class="section-head"><h2>Laptop age</h2></div>
 <div class="panel scroll"><table class="age-table"><thead><tr>${["Model year","Age","Total","AT_USER","IN_SERVICE","Free","Free, no issues"].map(x=>`<th scope="col">${x}</th>`).join("")}</tr></thead>
 <tbody>${data.rows.map((r,i)=>`<tr class="${i===5?"age-four":i===6||i===7?"age-five":""}"><th scope="row">${esc(r.year)}</th><td>${esc(r.age)}</td>${counts(r)}</tr>`).join("")}</tbody>
 <tfoot><tr><th colspan="2" scope="row">Total</th>${counts(data.totals)}</tr></tfoot></table></div>
 <p class="bi-help">Age follows the workbook’s model-year bands. Only assigned, in-service and free laptops count toward the total.</p></section>
 <section><div class="section-head"><h2>Replacement planning</h2></div>
 <form id="bi-inputs" class="bi-inputs"><label class="field">Average cost per laptop (€)<input name="unit_cost" type="number" step=".01" min="0" required value="${data.unit_cents/100}"></label>
 <label class="field">Expected additional employees<input name="extra_employees" type="number" step="1" min="0" required value="${data.extra_employees}"></label>
 <button class="mini" type="submit">Save assumptions</button></form>
 <div id="bi-output" class="panel bi-output" aria-live="polite">${forecast(data)}</div>
 <p class="bi-help">Fresh stock is free, marked “No Issues”, and from ${data.year-3}–${data.year}. Each scenario uses this stock first, then prices the remaining purchases.</p></section></div>`;
}
function recalculate(form){
 const seq=++forecastSeq,token=renderId;
 clearTimeout(forecastTimer);
 if(!form.checkValidity()){$("bi-output").textContent="Enter both planning assumptions to calculate the budget.";return;}
 const q=new URLSearchParams(new FormData(form));
 forecastTimer=setTimeout(async()=>{
  try{
   const data=await api("/api/bi?"+q);
   if(seq===forecastSeq&&token===renderId)$("bi-output").innerHTML=forecast(data);
  }catch(e){if(seq===forecastSeq&&token===renderId)$("bi-output").textContent=e.message;}
 },180);
}

async function power(token){
 const data=await api("/api/log?page="+logPage);
 if(token!==renderId)return;
 $("view").innerHTML=`<div class="section-head"><h2>Agent instructions</h2><button data-action="copy" aria-label="Copy agent instructions" title="Copy agent instructions">⧉ Copy</button></div>
 <textarea readonly class="prompt" id="prompt" aria-label="Read-only agent prompt">${esc(data.prompt)}</textarea>
 <div class="section-head"><h2>Command log</h2></div><div class="panel">${table(["Time","Operator","Command","Outcome"],data.rows.map(r=>[esc(r.time),esc(r.actor),`<details class="cut"><summary>${esc(JSON.parse(r.command)?.type||"Invalid command")}</summary><pre>${esc(r.command)}\n${esc(r.result)}</pre></details>`,esc(r.outcome)]))}${pager(data.page,data.size,data.total,"log")}</div>`;
}
function downloadComparison(){
 const keys=["finding","hostname","serial","user","inventory","assignee"];
 const quote=v=>'"'+String(v??"").replace(/^([=+@'-])/,"'$1").replaceAll('"','""')+'"';
 const body=[keys,...localCompare.map(r=>keys.map(k=>r[k]))].map(row=>row.map(quote).join(",")).join("\r\n");
 const a=document.createElement("a");a.href=URL.createObjectURL(new Blob(["\uFEFF",body],{type:"text/csv"}));a.download="LaptopList-comparison.csv";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
}
document.addEventListener("click",async e=>{
 const b=e.target.closest("button");if(!b)return;
 try{
  if(b.hasAttribute("data-tab")){
   const filter=b.dataset.tab;
   if(view==="laptops"){
    if(!filter)laptopStatuses=new Set(laptopStatuses.size===db.states.length?[]:db.states);
    else if(laptopStatuses.has(filter))laptopStatuses.delete(filter);
    else laptopStatuses.add(filter);
   }else tab=filter;
   pg=1;register();document.querySelector('[data-tab="'+CSS.escape(filter)+'"]').focus();return;
  }
  if(b.dataset.page){const n=Number(b.dataset.n);if(b.dataset.page==="log")logPage=n;else if(b.dataset.page==="history")historyPage=n;else pg=n;await render();return;}
  switch(b.dataset.action){
   case "close":$("dialog").close();break;
   case "create":case "edit":case "comment":case "lifecycle":editor(b.dataset.action);break;
   case "inventory":case "employees":case "compare":case "restore":fileForm(b.dataset.action);break;
   case "manual":fileForm("people");break;
   case "saved-workbook":await reviewSaved();break;
   case "back-to-edit":$("review-action").remove();$("edit-form").hidden=false;commandRetry=null;break;
   case "all-statuses":laptopStatuses=new Set(db.states);pg=1;register();break;
   case "verify":b.disabled=true;await run(commandRetry);break;
   case "apply":{
    const checked=[...document.querySelectorAll("[data-verify]:checked")].map(el=>activePreview.checks[Number(el.dataset.verify)]);
    if(checked.length!==activePreview.checks.length)throw Error("Confirm each listed exception before applying this import.");
    b.disabled=true;await run({type:"import.apply",data:{token:activePreview.token,verified:checked}});break;
   }
   case "exceptions":tab=tab?"":"exceptions";pg=1;comparison();break;
   case "dismiss":localCompare=null;compareContext=null;attachComparison();exchange();break;
   case "csv":downloadComparison();break;
   case "copy":
    try{await navigator.clipboard.writeText($("prompt").value);}catch{$("prompt").select();if(!document.execCommand("copy"))throw Error("Select the prompt and press Ctrl+C.");}
    message("Agent instructions copied.");break;
  }
 }catch(err){b.disabled=false;error(err);}
});
document.addEventListener("submit",async e=>{
 e.preventDefault();const f=e.target,b=e.submitter;if(b)b.disabled=true;
 try{
  if(f.id==="bi-inputs"){await run({type:"bi.update",data:{...Object.fromEntries(new FormData(f)),revision:biRevision}});return;}
  if(f.id==="console")await run($("command").value,true);
  if(f.id==="edit-form")await run(editPayload(f));
  if(f.id==="file-form")await fileSubmit(f);
 }catch(err){error(err,f.id==="console");}finally{if(b)b.disabled=false;}
});
document.addEventListener("input",e=>{
 if(e.target.id==="command"&&e.target.hasAttribute("aria-invalid"))clearCommandError();
 if(e.target.form?.id==="bi-inputs"){recalculate(e.target.form);return;}
 if(e.target.id==="search"){const i=e.target.selectionStart;search=e.target.value;pg=1;register();$("search").focus();$("search").setSelectionRange(i,i);}
});
document.addEventListener("change",e=>{if(e.target.id==="review-filter"){reviewFilter=e.target.value;if(reviewFilter){if(view==="laptops")laptopStatuses=new Set(db.states);else tab="";}pg=1;register();return;}if(e.target.id==="country-switch"){const next=new URL(location.href);next.searchParams.set("country",e.target.value);next.hash=view||"laptops";location.assign(next);return;}if(e.target.closest("#file-form")&&$("preview")){$("preview").innerHTML="";activePreview=null;}});
document.addEventListener("keydown",e=>{if(e.ctrlKey&&(e.key==="/"||e.code==="Slash")){e.preventDefault();if($("dialog").open)$("dialog").close();$("command").focus();}});
window.addEventListener("hashchange",()=>{pg=1;historyPage=1;logPage=1;tab="";search="";formMode="";message("");render().catch(error);});
refresh().catch(error);
