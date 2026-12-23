"use strict";
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
const paths = {
  candidates:"M9 18h6m-5 3h4M8 15c0-2-3-3-3-7a7 7 0 0 1 14 0c0 4-3 5-3 7z",
  expand:"M3 10V3h7 M14 3h7v7 M3 14v7h7 M14 21h7v-7",
  files:"M4 4h6l2 3h8v13H4z M4 10h16",
  doc:"M6 3h8l5 5v13H6z M14 3v6h5 M9 13h7 M9 17h5",
  chat:"M4 4h16v13H9l-5 4z M8 9h8 M8 13h5",
  flag:"M12 3 2 20h20z M12 9v4 M12 16v.4",
  refresh:"M20 11a8 8 0 1 0-2 6 M20 4v7h-7",
  find:"M16 10a6 6 0 1 1-12 0 6 6 0 1 1 12 0 M15 15l6 6",
  check:"m4 13 5 5L20 6", left:"m15 5-7 7 7 7",right:"m9 5 7 7-7 7",
  up:"m5 15 7-7 7 7", down:"m5 9 7 7 7-7",close:"m6 6 12 12M18 6 6 18",
  link:"M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-2 2 M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l2-2",
  plus:"M12 5v14M5 12h14", menu:"M3 6h18M3 12h18M3 18h18",
  pencil:"m15 5 4 4m-16 12 5-1 13-13-4-4L4 16z",
  diff:"M3 4h18v16H3z M12 4v16 M6 12h3 M15 12h3 M16.5 10.5v3",
  eye:"M2 12q10-15 20 0-10 15-20 0 M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
};
const icon = name => `<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
const button = (action, label, img="", cls="", value="", title="") =>
  `<button type="button" data-act="${action}" class="${cls}" data-value="${esc(JSON.stringify(value))}" ${title ? `title="${esc(title)}" aria-label="${esc(title)}"` : ""}>${img ? icon(img) : ""}${label}</button>`;
const count = n => `<span class="count">${n}</span>`;
const options = (pairs, key) => pairs.map(([k,v])=>`<option value="${esc(k)}" ${k===key?"selected":""}>${esc(v)}</option>`).join("");
const empty = text => `<div class="empty">${esc(text)}</div>`;
const params = new URLSearchParams(location.search);
let state, file, tab = "files", filter = "", unreviewed = false, preview = false, compact = true;
let commentFilter = ["open","resolved"].includes(params.get("comments")) ? params.get("comments") : "all";
let selectedComment;
let selectedCandidate=params.get("candidate");
let visible = [], focus = -1, drawer = "", panelLine = null, panelId = null, renderId = 0, timer, busy = false, solo = -1;
const page = $("page"), panel = $("panel"), modal = $("modal");
const push = '<span class="push"></span>';
let byId, byPath, matchingComments, issues, exceptions, issuesByPath, reviewed, feedRows;
const previews=new Map(), searchText=new Map();
function groupByPath(rows){
  const grouped=new Map();
  for(const row of rows){
    if(!grouped.has(row.path))grouped.set(row.path,[]);
    grouped.get(row.path).push(row);
  }
  return grouped;
}
function indexReview(){
  reviewed=new Set(state.reviewed);
  issues=new Map(state.findings.map(f=>[f.id,f]));
  exceptions=new Map(state.exceptions.map(f=>[f.id,f]));
  byId=new Map(state.comments.map(c=>{
    const f=finding(c.id)||exception(c.id);
    return [c.id,f?{...c,path:f.path,line:f.line,stale:f.stale}:c];
  }));
  matchingComments=[...byId.values()].filter(matchesStatus);
  byPath=groupByPath(matchingComments);
  issuesByPath=groupByPath(state.findings);
}
const read = path => reviewed.has(path);
const current = () => state.files[file];
const notes = path => byPath.get(path)||[];
const finding = id => issues.get(id);
const exception = id => exceptions.get(id);
const resolvedException = c => c.exception && c.status==="resolved" && !finding(c.id);
const thread = id => byId.get(id);
const threadId = id => "thread-"+JSON.stringify(id);
const warnings = path => issuesByPath.get(path)||[];
const commentStatus = c => c.status==="resolved" && !finding(c.id)?.changed_sources ? "resolved" : "open";
const matchesStatus = c => commentFilter==="all" || commentStatus(c)===commentFilter;
const groupStatus = comments => comments.some(c=>commentStatus(c)==="open")?"open":"resolved";
const showInNotes = f => commentFilter==="all" || (thread(f.id) && matchesStatus(thread(f.id)));
const reviewItems = path => [...warnings(path).filter(showInNotes), ...notes(path).filter(c=>!finding(c.id))];
function statusBadge(c){
  if(finding(c.id)?.changed_sources)return '<span class="warning-badge">Needs review</span>';
  if(!thread(c.id))return "";
  const status=commentStatus(c);
  const label=resolvedException(c)?"Resolved exception":status==="resolved"?"Resolved":"Open";
  return `<span class="pill comment-status ${status}">${label}</span>`;
}
function statusButton(c){
  if(!thread(c.id) || finding(c.id)?.changed_sources)return "";
  return commentStatus(c)==="resolved" ? button("reopen-comment","Reopen","","border",c.id)
    : button("resolve-comment","Resolve","check","border",c.id);
}
function statusFilter(comments=state.comments){
  const total=comments.length, open=comments.filter(c=>commentStatus(c)==="open").length;
  const choices=[["all","All ("+total+")"],["open","Open ("+open+")"],["resolved","Resolved ("+(total-open)+")"]];
  return `<label class="comment-filter">Comments<select aria-label="Comment status">${options(choices,commentFilter)}</select></label>`;
}
const decisionMatches = (f,d) => !f.changed_sources && d && JSON.stringify(d.recommendation)===JSON.stringify(f.recommendation);
const verdict = d => d.edited_text?"Accepted with edits":d.choice==="accept"?"Accepted":"Declined";
const badge = n => n ? `<span class="warning-badge" title="Advisories">${icon("flag")}${n}</span>` : "";
const query = () => $("query").value.trim().toLowerCase();
const primaryPath = path => path.endsWith("/SKILL.md") ? path.slice(0,-9) : path;
function notice(message) {
  clearTimeout(timer);
  $("notice").textContent = message;
  $("notice").hidden = !message;
  if (message) timer = setTimeout(()=> $("notice").hidden = true, 5800);
}
async function api(path, args={}, data) {
  const url = new URL(path, location.origin);
  if (state) url.searchParams.set("profile", state.name);
  for (const [k,v] of Object.entries(args)) if (v) url.searchParams.set(k,v);
  const res = await fetch(url, data ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)} : {});
  const result = await res.json();
  if (!res.ok) throw Error(result.error || res.statusText);
  return result;
}
async function load(name, refresh=false) {
  if (busy) return;
  busy = true;
  $("profiles").disabled = $("refresh").disabled = true;
  notice(refresh?"Rebuilding comparison…":"Reading sources…");
  try {
    const first = !state;
    const rebuild=refresh||!first;
    const oldFiles=state?.files||{};
    let selected=refresh ? panelId : null;
    if(first){
      const id=params.get("advisory")??params.get("discussion");
      selected=id!==null && params.get("idType")==="number" ? Number(id) : id;
    }
    const next = await api(rebuild?"/reload":"/snapshot",{profile:name},rebuild?{}:undefined);
    state = next;
    if(!refresh)previews.clear();
    for(const path of previews.keys()){
      if(oldFiles[path]?.fingerprint!==state.files[path]?.fingerprint)previews.delete(path);
    }
    searchText.clear();indexReview();
    $("profiles").innerHTML = options(state.profiles.map(p=>[p,p]),state.name);
    if (!refresh) {
      filter = state.sources.length===1 ? "all" : "target";
      $("query").value = "";
      selectedComment=null;
      unreviewed = false;
      drawer = "";
      if (first && ["files","chat","flag","candidates"].includes(params.get("view"))) tab = params.get("view");
      if (first) file = params.get("file");
      solo = -1;
      if (tab!=="files") filter=defaultFilter(tab);
      if(first && tab==="flag" && params.get("filter")==="exceptions")filter="exceptions";
      if(tab==="candidates" && selectedCandidate)filter=queue().find(c=>c.id===selectedCandidate)?.stage||filter;
    }
    const candidates = Object.keys(state.files).filter(p=>state.files[p].columns[state.target]);
    if (!Object.hasOwn(state.files,file)) {
      drawer="";solo=-1;
      file = candidates.filter(p=>state.files[p].changes.length && p.endsWith("/SKILL.md"))
        .sort((a,b)=>(state.refs[b]?.length||0)-(state.refs[a]?.length||0))[0]
        || candidates.find(p=>state.files[p].changes.length) || candidates[0] || Object.keys(state.files)[0] || "";
    }
    if (!candidates.length && tab==="files") {
      filter="all";
      if (state.comments.length) tab="chat";
    } else if (first && current()?.kind==="missing") filter="all";
    focus = first && Number(params.get("line")) ? rowFor(+params.get("line")) : -1;
    if(refresh && solo>=0 && !current()?.columns[solo])solo=-1;
    const linked=selected!=null && (finding(selected)||exception(selected)||thread(selected));
    if(refresh && panelLine && (!linked?.line || linked.path!==file))panelLine=null;
    if(linked?.line && tab==="files" && linked.path===file){
      focus=rowFor(linked.line);
      panelLine=linked.line;
      panelId=linked.id;
      if(first){
        const mode=params.get("panel");
        if(mode==="notes" || mode==="warnings")drawer=mode;
        else drawer=finding(linked.id) && !showInNotes(linked)?"warnings":"notes";
      }
    }
    if(first && selected==null && focus>=0 && tab==="files" && params.get("panel")==="notes"){
      panelLine=Number(params.get("line"));
      drawer="notes";
    }
    if (first && params.get("mode")==="preview") preview=true;
    draw();
    if(refresh){
      const paths=new Set([...Object.keys(oldFiles),...Object.keys(state.files)]);
      const changed=[...paths].filter(p=>oldFiles[p]?.fingerprint!==state.files[p]?.fingerprint).length;
      notice(`Comparison rebuilt · ${state.sources.length} source${state.sources.length===1?"":"s"} · ${changed} file${changed===1?"":"s"} changed`);
    }else notice("");
    if(first && tab!=="candidates" && params.get("candidate"))await candidate(params.get("candidate"));
  } catch(e) {
    if (!state) page.innerHTML = empty(e.message);
    else $("profiles").value=state.name;
    notice(e.message);
  } finally { busy=false; $("profiles").disabled=$("refresh").disabled=false; }
}
function rowFor(line) { return line && current() ? current().rows.findIndex(r=>r[state.target]===line) : -1; }
function writeUrl() {
  const p=new URLSearchParams({profile:state.name,view:tab,file});
  if(commentFilter!=="all")p.set("comments",commentFilter);
  if(tab==="flag" && filter==="exceptions")p.set("filter",filter);
  if(tab==="candidates" && selectedCandidate)p.set("candidate",selectedCandidate);
  if(tab==="files" && panelLine && drawer){
    p.set("panel",drawer);
    if(panelId!=null)p.set(finding(panelId)?"advisory":"discussion",panelId);
    if(typeof panelId==="number")p.set("idType","number");
  }
  const line=panelLine||current()?.rows[focus]?.[state.target];
  if (line) p.set("line",line);
  if(preview)p.set("mode","preview");
  const search="?"+p;
  if(location.search!==search)history.replaceState(null,"",search);
  document.title=(tab==="files"?file:"Skill review")+" · "+state.name;
}
const sides = () => state.sources.map((s,i)=>i).filter(i=>i!==state.base);
const labels = {missing:"Missing",changed:"Changed",new:"New",same:"Same"};
function dots(f){
  return sides().map(i=>{
    const kind=f.sides[i], label=state.sources[i].name+" · "+labels[kind]+" vs "+state.sources[state.base].name;
    return `<span role="img" class="side-dot ${kind}" title="${esc(label)}" aria-label="${esc(label)}"></span>`;
  }).join("");
}
function fileLegend(){
  const names=sides().map(i=>esc(state.sources[i].name));
  return `<div><b>${names.join(" / ")}</b> vs ${esc(state.sources[state.base].name)}</div>
    <div>${Object.entries(labels).map(([k,v])=>`<span><i class="side-dot ${k}"></i>${v}</span>`).join("")}</div>`;
}
function fileMatches(p) {
  const f=state.files[p], q=query();
  if (unreviewed && read(p)) return false;
  if (filter==="target" && !f.columns[state.target]) return false;
  if (filter==="changed" && !["changed","added","missing"].includes(f.kind)) return false;
  const target=f.sides[state.target], other=f.sides[sides().find(i=>i!==state.target)];
  if (filter==="both" && !(target==="changed" && other==="changed"))return false;
  if (filter==="onlyTarget" && !(target==="changed" && other!=="changed"))return false;
  if (filter==="onlyOther" && !(other==="changed" && target!=="changed"))return false;
  if (filter==="targetSame" && target!=="same")return false;
  if (filter==="targetNew" && target!=="new")return false;
  if (filter==="targetChanged" && (target==="same" || (!f.columns[state.target] && !f.columns[state.base])))return false;
  if (filter==="noted" && !notes(p).length) return false;
  if (filter==="flagged" && !warnings(p).length) return false;
  if (["added","missing","same"].includes(filter) && f.kind!==filter) return false;
  if(!q)return true;
  if(!searchText.has(p))searchText.set(p,[p,...f.columns.map(col=>col?.join("\n"))].join("\n").toLowerCase());
  return searchText.get(p).includes(q);
}
function feed() {
  const term=query();
  const rows=tab==="chat" ? [...matchingComments].reverse() : [
    ...state.findings.map(f=>({...thread(f.id),...f,commits:thread(f.id)?.commits})),
    ...state.comments.filter(c=>c.rule_id && !finding(c.id))];
  return rows.filter(c=>{
    if (filter==="current" && !finding(c.id)) return false;
    if (filter==="exceptions" && !resolvedException(c)) return false;
    if (filter==="past" && (finding(c.id)||resolvedException(c))) return false;
    if (filter==="undecided" && (!finding(c.id)||decisionMatches(c,c.decision))) return false;
    if (filter==="replied" && !c.reply || filter==="waiting" && c.reply || filter==="linked" && !c.commits?.length || filter==="stale" && !c.stale) return false;
    return !term || [c.path,c.rule_id,c.body,c.message,c.reply,c.id,c.recommendation?.summary,c.recommendation?.after,
      c.sr7_text,c.decision?.choice,c.decision?.edited_text,...(c.commits||[])].join(" ").toLowerCase().includes(term);
  });
}
const queue = () => state.candidates||[];
const eligible = () => queue().filter(c=>c.stage==="eligible");
const defaultFilter = key => key==="flag"?"current":key==="candidates"&&eligible().length?"eligible":"all";
const stages={eligible:"Eligible",design:"Needs design",approved:"Approved",rejected:"Rejected",revisit:"Needs review",adopted:"Legacy warnings",all:"All candidates"};
const lesson = row => row.rule?.title||row.lesson.note||row.proposal.summary||row.comment||row.id;
const ruleFields={title:"Title",level:"Level",method:"Method",principle:"Proposed rule",applies:"Applies to",exceptions:"Exceptions",owner:"Implementation owner",coverage:"Existing coverage",implementation:"Proposed implementation",fail:"Should flag",pass:"Should allow"};
function candidateList(){
  const rows=queue(), done=rows.filter(c=>["approved","adopted","rejected"].includes(c.stage)).length;
  $("progress").innerHTML=`<div class="flex">Decisions${push}<small>${done} / ${rows.length}</small></div>
    <progress aria-label="Candidate decisions" value="${done}" max="${rows.length||1}"></progress>`;
  $("query").placeholder="Find a candidate";
  const filters=Object.entries(stages).map(([key,label])=>[key,label+" ("+rows.filter(c=>key==="all"||key===c.stage).length+")"]);
  $("filters").innerHTML=`<select id="kind" aria-label="Candidate status">${options(filters,filter)}</select>`;
  $("kind").onchange=e=>{filter=e.target.value;draw();};
  const matches=rows.filter(c=>(filter==="all"||filter===c.stage) &&
    [c.id,c.path,c.comment,c.reply,lesson(c),...Object.values(c.rule||{}),c.decision.edited_text,c.change?.commit,...Object.keys(c.criteria)].join(" ").toLowerCase().includes(query()));
  visible=matches.map(c=>c.id);
  if(!visible.includes(selectedCandidate))selectedCandidate=visible[0];
  $("list").innerHTML=matches.map(c=>button("pick",
    `<small>${esc(c.id)}${filter==="all"?" · "+stages[c.stage]:""}</small><span>${esc(lesson(c))}</span>`,
    "",c.id===selectedCandidate?"pick sel":"pick",c.id)).join("")||empty("No matches");
  $("total").textContent=matches.length+" candidates";
}

function proposalBody(rule){
  if(!rule)return "";
  return `<div class="proposal">
    <div class="flex"><b>${esc(rule.level)}</b>${push}<span>${esc(rule.method)}</span></div>
    <strong>${esc(rule.principle)}</strong></div>
    <dl class="rule-plan">${["applies","exceptions","owner","coverage","implementation"].map(key=>
      `<dt>${ruleFields[key]}</dt><dd>${esc(rule[key])}</dd>`).join("")}</dl>
    <h3>Regression cases</h3>
    <div class="candidate-diff"><div class="cut"><b>Should flag</b><div>${esc(rule.fail)}</div></div>
      <div class="add"><b>Should allow</b><div>${esc(rule.pass)}</div></div></div>`;
}
function candidatePage(){
  const row=queue().find(c=>c.id===selectedCandidate);
  page.scrollTop=0;
  if(!row){
    page.innerHTML=empty(queue().length?"No candidates match. Change the filter or search.":"No verified changes yet. Link a commit to a discussion to check eligibility.");
    return;
  }
  const {id,stage,rule,change}=row;
  const index=visible.indexOf(id);
  const nav=visible.length>1?
    button("pick","","left","border",visible[(index+visible.length-1)%visible.length],"Previous candidate")+
    `<small>${index+1} of ${visible.length}</small>`+button("pick","","right","border",visible[(index+1)%visible.length],"Next candidate"):"";
  const refine=button("refine",rule?"Edit proposal":"Draft rule","pencil","border",id);
  const controls=stage==="eligible"?button("adopt","Approve for implementation","check","primary",id)+refine+button("reject","Reject","close","border",id):
    stage==="design"?refine:stage==="rejected"?button("reopen","Reopen","","border",id):
    (stage==="approved"?refine:"")+button("withdraw",stage==="adopted"?"Withdraw warning":stage==="approved"?"Clear approval and edits":"Clear saved choice","","border",id);
  const details=[["Original suggestion",row.proposal.after],["Accepted wording",row.decision.edited_text],
    ["Comment",row.comment],["Previous reply",row.previous_reply],["Reply",row.reply],...Object.entries(row.criteria)];
  page.innerHTML=`<div class="feed candidate-view">
    <div class="flex"><span class="pill">${row.saved_status==="draft"&&stage==="eligible"?"Edited draft":stages[stage]}</span><small>${esc(id)}</small>${push}${nav}</div>
    <h2>${esc(lesson(row))}</h2>
    ${stage!=="eligible"?`<p>${esc(row.advice)}</p>`:""}
    ${stage==="revisit"?`<details><summary>Previously saved decision</summary><pre>${esc(JSON.stringify(row.saved_rule,null,2))}</pre></details>`:""}
    ${proposalBody(rule)}
    <div class="flex rule-actions">${controls}</div>
    <div class="flex"><h3>Evidence</h3>${push}${button("edit","Edit or reply","chat","border",id)}</div>
    <div class="flex">${button("jump",esc(row.path),"diff","source-path",id,"View in comparison")}${push}
      ${change?button("commit",esc(change.commit.slice(0,10)),"link","",change.commit,"View commit"):""}</div>
    ${details.filter(([,text])=>text).map(([label,text])=>`<p><b>${esc(label)}</b> · ${esc(text)}</p>`).join("")}
    ${change?`<div class="candidate-diff">
      <div class="cut"><b>Before</b><code>${highlight(change.removed,change.added)}</code></div>
      <div class="add"><b>Committed</b><code>${highlight(change.added,change.removed)}</code></div>
    </div>`:""}
    ${row.evidence.filter(e=>e.diff).map(e=>`<details><summary>File diff · ${esc(e.commit.slice(0,10))} · ${esc(e.result)}</summary><pre>${esc(e.diff)}${e.truncated?"\n… truncated":""}</pre></details>`).join("")}
  </div>`;
}

async function decideCandidate(row,operation,rule){
  await save({action:"candidate",operation,id:row.id,etag:row.etag,rule});
  if(tab==="candidates" && ((!visible.length && !query())||["refine","reopen"].includes(operation))){
    filter="all";selectedCandidate=row.id;draw();
  }
  notice({adopt:"Approved for implementation. No checks enabled.",withdraw:"Choice cleared",reject:"Candidate rejected",reopen:"Draft restored",refine:"Rule proposal saved"}[operation]);
}
function refineCandidate(row){
  const values=row.rule||{title:row.lesson.note||row.proposal.summary||""};
  dialog(row.rule?"Edit rule proposal":"Draft a reusable rule",`<small>${esc(row.path)}</small>
    <form class="rule-editor">${Object.entries(ruleFields).map(([key,label])=>
      `<label>${label}<textarea name="${key}" required maxlength="2000" rows="${["title","level","method"].includes(key)?1:3}">${esc(values[key])}</textarea></label>`).join("")}
    <div role="alert"></div><div class="flex"><small>Saving returns this proposal to draft.</small>${push}${button("cancel","Cancel","","border")}
    <button type="submit" class="primary">Save draft</button></div></form>`);
  const form=modal.querySelector("form");
  form.elements.title.focus();
  form.onsubmit=async e=>{
    e.preventDefault();
    try{await decideCandidate(row,"refine",Object.fromEntries(new FormData(form)));modal.close();}
    catch(error){form.querySelector("[role=alert]").textContent=error.message;}
  };
}
function drawList() {
  const browsing=tab==="files", total=Object.keys(state.files).length, reviewed=state.reviewed.length;
  $("tabs").innerHTML=[["files","Files",total],["chat","Discussions",matchingComments.length],["flag","Advisories",state.findings.length],["candidates","Lint candidates",eligible().length]]
    .map(([key,label,n])=>button("tab",label+" "+count(n),key,tab===key?"on":"",key)).join("");
  $("legend").hidden=!browsing||state.sources.length<2;
  if(!$("legend").hidden)$("legend").innerHTML=fileLegend();
  if(tab==="candidates")return candidateList();
  const n = browsing?reviewed:tab==="chat"?matchingComments.filter(c=>c.reply).length:state.findings.filter(f=>decisionMatches(f,thread(f.id)?.decision)).length;
  const max = browsing?total:tab==="chat"?matchingComments.length:state.findings.length;
  $("progress").innerHTML=`<div class="flex">${browsing?"Review progress":tab==="chat"?"With replies":"Decisions"}${push}<small>${n} / ${max}</small></div><progress aria-label="Progress" value="${n}" max="${max||1}"></progress>`;
  $("query").placeholder=browsing?"Find a file or text":tab==="flag"?"Search advisories":"Search discussions";
  const filters = browsing ? [["target","Target files"],["all","All files"],...(state.sources.length===1?[]:
    [["changed","All differences"],...(state.sources.length===3?[["targetChanged","Target vs base"],["both","Both sides changed"],
      ["onlyTarget","Only "+state.sources[state.target].name+" changed"],["onlyOther","Only "+state.sources[sides().find(i=>i!==state.target)].name+" changed"],
      ["targetSame","Target same as base"],["targetNew","Target new vs base"]]:[]),["added","Target only"],["missing","Missing in target"],["same","Identical"]]),["noted","With comments"]] :
    [["all","All discussions"],...(tab==="flag"?[["current","Current warnings"],["undecided","Needs decision"],["exceptions","Resolved exceptions ("+state.comments.filter(resolvedException).length+")"],["past","Past discussions"]]:[]),["waiting","Awaiting reply"],["replied","With reply"],["linked","Linked commits"],["stale","Original line changed"]];
  if (browsing && state.findings.length) filters.push(["flagged","With advisories"]);
  $("filters").innerHTML=`<select id="kind" aria-label="Filter">${options(filters,filter)}</select>`+(browsing?button("unread","Unreviewed","",unreviewed?"active":"border"):"");
  if(browsing || tab==="chat")$("filters").insertAdjacentHTML("beforeend",statusFilter());
  $("kind").onchange=e=>{filter=e.target.value;drawList();if (!browsing) drawPage();else if(visible.length && !visible.includes(file)) go(visible[0]);};
  let html="";
  if (browsing) {
    visible=Object.keys(state.files).filter(fileMatches);
    let last="", lastFolder="";
    const listed=new Set(visible);
    for (const p of visible) {
      const f=state.files[p], pieces=p.split("/"), group=pieces[0]==="agents"?"Agents":pieces.length===1?"Documents":"Skills";
      if (last!==group) html+=`<div class="group">${esc(group)}</div>`;
      last=group;
      const nested=group==="Skills"&&pieces.length>2;
      const label=nested ? pieces.at(-1) : group==="Skills" ? primaryPath(p) : pieces.slice(1).join("/")||p;
      if(nested && lastFolder!==pieces[0] && !listed.has(pieces[0]+"/SKILL.md"))
        html+=`<div class="group">${esc(pieces[0])}</div>`;
      lastFolder=pieces[0];
      const comments=notes(p);
      const counter=comments.length?`<span class="count comment-status ${groupStatus(comments)}">${comments.length}</span>`:"";
      html+=button("file",`${dots(f)}<span class="ellipsis">${esc(label)}</span>${push}${badge(warnings(p).length)}${counter}${read(p)?icon("check"):""}`,"",(nested?"nested ":"")+(p===file?"sel":read(p)?"read":""),p,p);
    }
    $("total").textContent=visible.length+" files";
  } else {
    feedRows=feed();
    for (const c of feedRows) html+=button("scroll",`${tab==="chat"?statusBadge(c):""}<span class="ellipsis">${esc(c.rule_id?c.rule_id+" · ":"")}${esc(primaryPath(c.path))}</span>${push}${c.decision?icon(c.decision.choice==="accept"?"check":"close"):c.reply?icon("check"):c.body?icon("chat"):""}`,"","",threadId(c.id));
    $("total").textContent=feedRows.length+" results";
  }
  $("list").innerHTML=html||empty("No matches");
}
function openTab(next) {
  selectedComment=null;
  tab=next; filter=tab==="files"&&current()?.kind!=="missing"?"target":defaultFilter(tab);
  $("query").value="";drawer="";unreviewed=false;draw();
}
function go(path,line,showComment=false) {
  if (!Object.hasOwn(state.files,path)) return notice("This file is outside the comparison.");
  const listed=tab==="files" && visible.includes(path);
  if (tab!=="files"){tab="files";filter="all";$("query").value="";}
  file=path;
  if(line || !current().columns[solo])solo=-1;
  if (!fileMatches(path)){filter="all";unreviewed=false;$("query").value="";}
  focus=rowFor(line); if (line) preview=false;
  if(!showComment)selectedComment=null;
  drawer=showComment?"notes":"";
  panelLine=showComment?line:null;
  document.body.classList.remove("menu");
  if(!listed)return draw();
  const list=$("list");
  const old=list.querySelector(".sel");
  if(old){
    old.classList.remove("sel");
    old.classList.toggle("read",read(JSON.parse(old.dataset.value)));
  }
  const next=list.querySelector(`[data-value="${CSS.escape(JSON.stringify(path))}"]`);
  if(!next)return draw();
  next.classList.remove("read");
  next.classList.add("sel");
  drawPage();drawPanel();
  next.scrollIntoView({block:"nearest"});
}
function step(amount){
  const i=visible.indexOf(file);
  if (visible.length) go(visible[(i+amount+visible.length)%visible.length]);
}
const commentButtons=button("prev-comment","","up","border","","Previous open comment ([)")+
  button("next-comment","Next open","down","border","","Next open comment (])");
function focusComment(id){
  selectedComment=id;
  document.body.classList.remove("menu");
  const card=$(id);
  card.focus({preventScroll:true});
  card.scrollIntoView({block:"start"});
}
function stepComment(by){
  const files=tab==="files";
  const rows=files ? visible.flatMap(path=>notes(path).slice().sort((a,b)=>a.line-b.line)) : feedRows.slice();
  if(by<0)rows.reverse();
  const index=rows.findIndex(c=>threadId(c.id)===selectedComment);
  let start=index+1;
  if(files && index<0 && visible.includes(file)){
    start=Math.max(0,rows.findIndex(c=>by>0?c.path>=file:c.path<=file));
  }
  for(let i=0;i<rows.length;i++){
    const c=rows[(start+i)%rows.length];
    if(commentStatus(c)==="resolved")continue;
    if(files){panelId=c.id;go(c.path,c.line,true);}
    focusComment(threadId(c.id));
    return;
  }
  notice("No open comments match these filters.");
}
function change(by){
  const changes=current().changes;
  if (!changes.length) return;
  const starts=changes.filter((n,i)=>!i||n!==changes[i-1]+1);
  focus=(by>0 ? starts.find(n=>n>focus)??starts[0] : starts.findLast(n=>n<focus)??starts.at(-1));
  const row=$("r"+focus);
  if(!row){preview=false;drawPage();return;}
  page.querySelector(".focus")?.classList.remove("focus");
  row.classList.add("focus");
  writeUrl();
  row.scrollIntoView({block:"start",inline:"nearest"});
}
function draw(position){
  drawList();drawPage(position);drawPanel();
  $("list").querySelector(".sel")?.scrollIntoView({block:"nearest"});
}
function toolbar(){
  const f=current(), done=read(file);
  const menu=button("menu","","menu","","","Files").replace("<button",'<button id="menu"');
  const title=tab==="files"?file:tab==="chat"?"Discussions":tab==="candidates"?"Lint candidates":"Lint advisories";
  if(tab==="candidates"){
    $("toolbar").innerHTML=menu+`<div class="title">${icon(tab)}${title}</div>${push}<small>${eligible().length} eligible</small>`;
    $("actions").textContent="Review reusable rules. Approval saves the proposal privately and leaves checks unchanged.";
    return;
  }
  $("toolbar").innerHTML=menu+`<div class="title">${icon(tab==="files"?"doc":tab)}<span title="${esc(title)}">${esc(title)}</span></div>`+push+
    (tab==="files"?`<div class="seg">${button("source",state.sources.length===1?"Source":"Diff","diff",!preview?"on":"")}${button("preview","Preview","eye",preview?"on":"")}</div>`+
    button("review",done?"Reviewed":"Mark reviewed","check",done?"active":"primary","",done?"Reopen for review":"Mark reviewed"):count(feedRows.length));
  $("actions").innerHTML=tab==="files"?button("refs","References "+count(state.refs[file]?.length||0),"link",drawer==="refs"?"active":"")+
    (warnings(file).length?button("warnings","Advisories "+count(warnings(file).length),"flag","warning-badge"):"")+
    button("notes","Comments "+count(notes(file).length),"chat",drawer==="notes"?"active":"")+
    (drawer==="notes"?"":commentButtons)+button("new","Comment","plus","optional")+push+
    (solo>=0?button("all-sides","All sources","diff","border"):!preview&&state.sources.length>1?button("compact",compact?"Show all lines":"Hide unchanged","","border")+
    button("prev-change","","up","","","Previous change")+`<small>${f.changes.length} changed lines</small>`+button("next-change","","down","","","Next change"):"")+
    button("prev","","left","border","","Previous file")+button("next","","right","border","","Next file"):
    tab==="chat"?commentButtons+"Comments, replies and linked commits in this comparison.":
    !state.hasScan?"No snapshot supplied. Start with --advisories FILE to load warnings.":
    !state.scanHead?"Snapshot loaded without a target revision.":`Snapshot ${esc(state.scanHead.slice(0,9))} · ${state.scanHead===state.sources[state.target].revision?"Advisory only":"Target revision changed. Refresh the scan."}`;
}

function highlight(value, reference){
  if (!value || !reference || value===reference) return esc(value);
  let a=0, b=0;
  while (a<value.length && value[a]===reference[a]) a++;
  while (b<value.length-a && b<reference.length-a && value.at(-1-b)===reference.at(-1-b)) b++;
  if (a+b < 8) return esc(value);
  return esc(value.slice(0,a))+"<mark>"+esc(value.slice(a,value.length-b))+"</mark>"+esc(value.slice(value.length-b));
}
function warningButton(f) {
  const c=thread(f.id), decided=decisionMatches(f,c?.decision);
  const label=esc(f.rule_id)+" · "+(decided?verdict(c.decision):"Review advisory");
  const visible=showInNotes(f);
  return button("advisory",label+(visible && c?.body?" "+icon("chat"):""),"flag","inline-warning",f.id);
}
function lines(f) {
  const flagged=warnings(file);
  const marked=new Map();
  for(const c of notes(file)){
    if(c.line && marked.get(c.line)!=="open")marked.set(c.line,commentStatus(c));
  }
  for(const f of flagged)if(f.line && !marked.has(f.line))marked.set(f.line,"flagged");
  if(solo>=0 && !f.columns[solo])return empty("File absent");
  const keep=new Set();
  for (const row of [...f.changes,focus,...[...marked.keys()].map(rowFor)]) {
    if(row>=0) for(let i=row-2;i<=row+2;i++) keep.add(i);
  }
  let result="";
  for(let n=0;n<f.rows.length;n++){
    if(solo>=0 && !f.rows[n][solo])continue;
    if(solo<0 && compact && f.changes.length && !keep.has(n)) {
      let j=n+1;
      while(j<f.rows.length && !keep.has(j))j++;
      if(j-n>2){result+=button("expand",`Show ${j-n} unchanged lines`,"","fold",n);n=j-1;continue;}
    }
    const row=f.rows[n], base=row[state.base], original=base?f.columns[state.base][base-1]:null;
    result+=`<div class="row ${focus===n?"focus":""}" id="r${n}">`+row.map((num,i)=>{
      if(solo>=0&&solo!==i)return "";
      if(!num) return '<div class="cell gap"></div>';
      const text=f.columns[i][num-1];
      let style="";
      if(i===state.base && row.some(k=>!k)) style="cut";
      if(i!==state.base && text!==original) style=base?"edit":"add";
      const mark=marked.get(num);
      const action=mark==="flagged" && commentFilter!=="all"?"line-warnings":mark?"line-notes":"line";
      const title=mark==="flagged"?"Show advisories on line ":mark?"Show comments on line ":"Comment on line ";
      const number=i===state.target ? button(action,String(num),"",mark?"ln has "+mark:"ln",num,title+num):`<span class="ln">${num}</span>`;
      const flags=i===state.target?flagged.filter(f=>f.line===num).map(warningButton).join(""):"";
      const code=`<code>${solo>=0?esc(text):highlight(text,original)}</code>`;
      return `<div class="cell ${solo>=0?"":style} ${flags?"flagged":""}">${number}${flags?`<div class="annotated">${code}${flags}</div>`:code}</div>`;
    }).join("")+"</div>";
  }
  return result||empty("Empty file");
}
function shortRef(s){
  if (s.ref==="WORKTREE") return "Working tree";
  return s.ref===s.revision ? s.revision.slice(0,8) : s.ref;
}
function resolutionHistory(c) {
  if (!c.status_history?.length) return "";
  const rows=c.status_history.map(({status,at})=>{
    const date=new Date(at).toLocaleString(undefined,{dateStyle:"medium",timeStyle:"medium"});
    return `<li>${status==="resolved"?"Resolved":"Reopened"} · <time datetime="${esc(at)}">${esc(date)}</time></li>`;
  });
  return `<details><summary>Resolution history</summary><ol>${rows.join("")}</ol></details>`;
}
function previewNote(c) {
  const label=c.stale?"Original line changed":c.line?"Line "+c.line:"File comment";
  const title=c.body||c.decision?.recommendation?.summary||c.rule_id;
  return `<div class="preview-note ${commentStatus(c)}" data-note="${esc(c.id)}">
    <div class="flex">${icon("chat")}<small>${label}</small>${statusBadge(c)}${push}${statusButton(c)}
      ${button("edit","Edit","pencil","",c.id,"Edit comment or reply")}</div>
    ${title?`<div>${esc(title)}</div>`:""}
    ${c.reply?`<div class="reply"><b>Reply</b> · ${esc(c.reply)}</div>`:""}
    ${resolutionHistory(c)}
    ${c.stale && c.sr7_text?`<details><summary>Original text</summary>${esc(c.sr7_text)}</details>`:""}
  </div>`;
}
function annotatePreview(box){
  const article=box.querySelector(`article[data-side="${state.target}"]`);
  if(!article)return;
  const blocks=[...article.querySelectorAll("[data-lines]")];
  const byLine=new Map(), regions=new Map();
  for(const block of blocks){
    const [first,last]=block.dataset.lines.split(" ").map(Number);
    const anchor=block.closest("table,pre")||block;
    if(!regions.has(anchor))regions.set(anchor,{first,last,notes:[],warnings:[]});
    for(let line=first;line<=last;line++)byLine.set(line,anchor);
  }
  const other=[];
  for(const c of notes(file)){
    const region=regions.get(byLine.get(c.line));
    (region?.notes||other).push(c);
  }
  for(const f of warnings(file))regions.get(byLine.get(f.line))?.warnings.push(f);
  for(const [anchor,region] of regions){
    const {first,last,notes,warnings}=region;
    if(!notes.length && !warnings.length && anchor.matches("ul,ol,blockquote"))continue;
    const control=button("preview-add","","plus","preview-add",first+" "+last,"Comment on line "+first+(last>first?"–"+last:""));
    const inline=anchor.matches("li,blockquote");
    let host=anchor;
    if(anchor.matches("hr,details,pre,table,ul,ol")){
      host=document.createElement("div");
      anchor.before(host);host.append(anchor);
    }
    host.classList.add("review-block");
    if(warnings.length)host.classList.add("flagged");
    if(notes.length)host.classList.add("commented",groupStatus(notes));
    const nested=inline && !anchor.firstChild?.textContent.trim() && anchor.firstElementChild?.hasAttribute("data-lines");
    if(!nested)host.insertAdjacentHTML("afterbegin",control);
    if(warnings.length)host.insertAdjacentHTML(inline?"afterbegin":"beforebegin",warnings.map(warningButton).join(""));
    if(notes.length)host.insertAdjacentHTML(inline?"beforeend":"afterend",notes.map(previewNote).join(""));
  }
  if(other.length)article.insertAdjacentHTML("afterbegin",`<details class="file-notes">
    <summary>File and unplaced comments (${other.length})</summary>${other.map(previewNote).join("")}</details>`);
  return byLine;
}
function drawPage(position){
  writeUrl();
  const turn=++renderId;
  if (tab==="files" && !current()) {
    $("toolbar").textContent="Files";
    $("actions").textContent="";
    page.innerHTML=empty("No Markdown in this snapshot. Discussions are still available.");
    return;
  }
  toolbar();
  if(tab==="candidates")return candidatePage();
  if(tab!=="files") {
    const list=page.firstElementChild;
    if(tab==="chat" && feedRows.length && list?.comments===state.comments){
      const matches=new Set(feedRows.map(c=>threadId(c.id)));
      for(const el of list.children)el.hidden=!matches.has(el.id);
    }else{
      page.innerHTML='<div class="feed">'+(feedRows.map(card).join("")||empty("No matching discussions"))+'</div>';
      if(tab==="chat" && feedRows.length===state.comments.length)page.firstElementChild.comments=state.comments;
    }
    page.scrollTop=0;return;
  }
  const f=current();
  const heads=state.sources.map((s,i)=>solo>=0&&solo!==i?"":`<div class="source ${s.target?"target":i===state.base?"base":""}" title="${esc(s.path)} · ${esc(s.revision||s.ref)}"><span class="dot"></span>
    <span class="ellipsis">${esc(s.name)}</span>${s.target?'<span class="info">Target</span>':i===state.base?'<span class="info">Base</span>':""}${push}<small class="ellipsis">${f.columns[i]?esc(shortRef(s)):"Absent"}</small>${state.sources.length>1&&f.columns[i]?button("solo","",solo===i?"close":"expand","",i,solo===i?"Show all sources":"Focus "+s.name):""}</div>`).join("");
  page.innerHTML=`<div class="sheet n${solo>=0?1:state.sources.length}"><div class="headers">${heads}</div>${preview?'<div class="previews"></div>':lines(f)}</div>`;
  page.scrollTop=0;
  if(preview){
    // Only the unannotated HTML is reusable. Notes and warnings come from the current state.
    const path=file;
    if(!previews.has(path)){
      const request=api("/details",{path}).catch(error=>{
        if(previews.get(path)===request)previews.delete(path);
        throw error;
      });
      if(previews.size>=12)previews.delete(previews.keys().next().value);
      previews.set(path,request);
    }
    previews.get(path).then(({html})=>{
      if(turn!==renderId)return;
      const box=page.querySelector(".previews");
      box.innerHTML=html.map((text,i)=>solo>=0&&solo!==i?"":`<article data-side="${i}">${text??empty("File absent")}</article>`).join("");
      const byLine=annotatePreview(box);
      if(position){
        const details=box.querySelector(".file-notes");
        if(details && position.unplaced)details.open=true;
        page.scrollTo(position.left,position.top);
      }else{
        const targetLine=panelLine||current().rows[focus]?.[state.target];
        byLine?.get(targetLine)?.scrollIntoView({block:"start",inline:"nearest"});
      }
      for(const link of box.querySelectorAll("a")){
        const href=link.getAttribute("href");
        if(/^https?:\/\//i.test(href)){link.target="_blank";link.rel="noopener noreferrer";continue;}
        link.removeAttribute("href");
        if (!href || href.startsWith("#")) continue;
        const route = new URL(href,"http://review.local/"+file);
        const dest=decodeURIComponent(route.pathname.slice(1)).replace(/^skills\//,"");
        if(Object.hasOwn(state.files,dest)){
          link.href="#"; link.onclick=e=>{e.preventDefault();go(dest);};
        }
      }
    }).catch(e=>notice(e.message));
  } else if(position) {
    page.scrollTo(position.left,position.top);
  } else if(focus>=0) {
    const row=$("r"+focus);
    (row?.querySelector(".flagged")||row)?.scrollIntoView({block:"start",inline:"nearest"});
  }
}
function context(f, radius=tab==="files"?0:2) {
  const live=f.line && !f.stale && state.files[f.path]?.columns[state.target];
  const lines=live || f.context?.lines || [f.sr7_text];
  const first=live?1:f.context?.start||f.sr7_line;
  const line=live?f.line:f.sr7_line, index=line-first;
  const reason=f.stale?"Source changed or moved ambiguously. Refresh the scan.":f.outside?"Outside the Markdown comparison":"";
  const status=reason?`<p class="muted">${reason}</p>`:"";
  if(!line || lines[index]==null || (!live && !f.context && lines[index].length<2))return status;
  const target=lines[index], before=f.recommendation?.before;
  const at=before?target.indexOf(before):-1;
  const marked=at<0?esc(target):esc(target.slice(0,at))+"<mark>"+esc(before)+"</mark>"+esc(target.slice(at+before.length));
  const row=(i)=>`<div class="excerpt-row ${i===index?"hit":""}"><span>${i+first}</span><code>${i===index?marked:esc(lines[i])}</code></div>`;
  let heading="";
  if(live)for(let i=index;i>=0;i--){
    const match=lines[i].match(/^#{1,6}\s+(.+)/);
    if(match){heading=match[1];break;}
  }
  const start=Math.max(0,index-radius), end=Math.min(lines.length,index+radius+1);
  const render=(a,b)=>lines.slice(a,b).map((_,i)=>row(a+i)).join("");
  return status+`<div class="excerpt" data-radius="${radius}">
    <div class="flex"><b>${esc(live?heading||"Target source":"Scan excerpt")}</b>${push}<small>Line ${line}</small></div>
    ${render(start,end)}
    ${live && (start || end<lines.length)?button("context","Show more lines","expand","more",f.id):""}
    </div>`;
}
function recommendation(f,c){
  const decision=c.decision, proposal=f?.recommendation;
  if(!proposal && !decision)return "";
  const current=proposal && decisionMatches(f,decision);
  const previous=decision && !current;
  const choice=proposal && !f.stale && !current && !resolvedException(c);
  const render=(p,edited,editable)=>`<strong>${esc(p.summary)}</strong>
    ${p.reason?`<p>${esc(p.reason)}</p>`:""}
    ${p.after!=null?`<div class="replacement">
      <div class="flex"><small>${edited?"Your wording":"Proposed text"}</small>${push}
      ${editable?button("revise","Edit proposal","pencil","border",c.id):""}</div>
      <code>${esc(edited||p.after)}</code>
      ${edited?`<details><summary>Original proposal</summary><code>${esc(p.after)}</code></details>`:""}
    </div>`:""}`;
  return `<div class="proposal">
    ${previous?`<details><summary>${verdict(decision)} · Earlier recommendation</summary>${render(decision.recommendation,decision.edited_text,false)}</details>`:""}
    ${proposal?`<div class="flex"><b>Recommendation</b>${push}${current?`<span class="pill">${verdict(decision)}</span>`:""}</div>
      ${render(proposal,current && decision.edited_text,!f.stale && !resolvedException(c))}`:""}
    <div class="flex">
    ${choice?button("accept","Accept","check","primary",c.id)+button("decline","Decline","close","border",c.id):""}
    ${decision?button("clear","Undo decision","","border",c.id):""}
    ${button("edit",c.body?"Edit comment or reply":"Comment","chat","border",c.id)}
    ${choice||decision?"<small>Records your decision only. Files stay unchanged.</small>":""}</div></div>`;
}
function card(c) {
  const f=finding(c.id)||exception(c.id);
  c=thread(c.id)||c;
  const path=f?f.path:c.path;
  const candidateId=f?.review_id??(c.etag && c.id);
  const commits = c.commits || [];
  const evidence = commits.length ? commits : [...(c.reply||"").matchAll(/\b[0-9a-f]{7,40}\b/g)].map(m=>m[0]).filter(h=>Object.keys(state.recent).some(k=>k.startsWith(h)));
  const number = f?f.line:c.line;
  const caption = (f?path:primaryPath(path))+(number?" · "+number:"");
  const jump = Object.hasOwn(state.files,path) ? button("jump",esc(caption),f?"diff":"","path",c.id,f?"View in comparison":"") : `<b>${esc(caption)}</b>`;
  return `<div class="thread${thread(c.id)?" "+commentStatus(c):""}" tabindex="-1" id="${esc(threadId(c.id))}">
    <div class="flex">${c.rule_id?`<span class="pill">${esc(c.rule_id)}</span>`:""}${jump}
    ${!f&&c.stale?'<small>Original line changed</small>':""}${statusBadge(c)}</div>
    ${f?.changed_sources?`<p>Source or caller changed · ${esc(f.changed_sources.join(", "))}</p>`:""}
    ${resolutionHistory(c)}
    ${resolvedException(c)?`<details><summary>Watched files</summary>${Object.keys(c.exception).map(p=>`<p>${esc(p)}</p>`).join("")}</details>`:""}
    ${f?`<p class="warning-text">${esc(f.message)}</p>${context(f)}`:""}
    ${!f && c.sr7_text && c.sr7_text.length>1?`<details><summary>Source text</summary><blockquote>${esc(c.sr7_text)}</blockquote></details>`:""}
    ${c.rule_id&&state.rules[c.rule_id]?`<details><summary>Review criterion</summary>${esc(state.rules[c.rule_id])}</details>`:""}
    ${recommendation(f,c)}
    ${c.body?`<p>${c.rule_id?"<b>Comment</b> · ":""}${esc(c.body)}</p>`:""}
    ${c.reply?`<div class="reply"><b>Reply</b><p>${esc(c.reply)}</p></div>`:""}
    <div class="flex">${f?.recommendation||c.decision?"":button("edit",c.body?"Edit or reply":"Comment","chat","border",c.id)}
    ${statusButton(c)}
    ${typeof candidateId==="string"?button("candidate","Lint candidate","flag","",candidateId):""}
    ${evidence.map(h=>button("commit",(commits.length?"":"Cited ")+esc(h.slice(0,9)),"link","",h,"View commit")).join("")}
    ${push}<small>${esc(c.created?.slice(0,10))}</small></div></div>`;
}
function drawPanel(line=panelLine,id=panelId) {
  const activeLine=line||panelLine;
  const warning=activeLine && (finding(id)||warnings(file).find(f=>f.line===activeLine));
  const marker=warning && page.querySelector(`.inline-warning[data-value="${CSS.escape(JSON.stringify(warning.id))}"]`);
  const top=marker?.getBoundingClientRect().top;
  panelLine=drawer==="notes" || drawer==="warnings"?line:null;
  const refs=drawer==="refs";
  const inScope=c=>!panelLine||c.line===panelLine;
  const items=(drawer==="warnings"?warnings(file):reviewItems(file)).filter(inScope);
  panelId=panelLine ? (items.find(c=>c.id===id)||items[0])?.id : null;
  const advisory=drawer==="warnings" || (!refs && items.some(c=>finding(c.id)));
  panel.classList.toggle("advisory",advisory);
  panel.hidden=!drawer;
  if(marker){
    page.scrollTop+=marker.getBoundingClientRect().top-top;
    marker.scrollIntoView({block:"nearest",inline:"nearest"});
  }
  writeUrl();
  if(!drawer){panel.replaceChildren();return;}
  const content=refs ? (state.refs[file]||[]).map(([path,n,kind,text])=>
    button("ref",`<b>${esc(primaryPath(path))}</b><small> · ${n} · ${kind}</small><p>${esc(text)}</p>`,"","jump",[path,n])).join("") :
    items.map(card).join("");
  panel.innerHTML=`<div class="flex"><b>${refs?"Incoming references":panelLine?"Line "+panelLine:drawer==="warnings"?"File advisories":"File discussions"}</b>${push}
    ${refs||drawer==="warnings"?"":button("line",advisory?"Separate comment":"Comment","plus","",panelLine||"")}${button("close","","close","","","Close panel")}</div>`+
    (drawer==="notes"?statusFilter([...byId.values()].filter(c=>c.path===file && inScope(c))):"")+
    (content||empty(refs?"No incoming references":commentFilter==="all"?"Start a discussion":"No matching discussions"));
  if(drawer==="notes")panel.firstElementChild.insertAdjacentHTML("beforeend",`<div class="flex comment-nav">${commentButtons}</div>`);
  panel.scrollTop=0;
}
function dialog(title,body,cls=""){
  modal.className=cls;
  modal.innerHTML=`<div class="flex"><h2>${esc(title)}</h2>${push}${button("cancel","","close","","","Close")}</div>${body}`;
  modal.showModal();
}
async function candidate(id){
  const row=await api("/candidate",{id});
  const fields=[
    ["Prior lesson",row.lesson.note],...Object.entries(row.criteria),["Review anchor",row.anchor],
    ["Proposal",row.proposal.summary],["Suggested text",row.proposal.after],
    ["Decision",row.decision.choice],["Accepted wording",row.decision.edited_text],
    ["Comment",row.comment],["Previous reply",row.previous_reply],["Reply",row.reply]
  ];
  const command=row.stage==="eligible"?"--approve":row.saved_status?"--withdraw":"";
  dialog("Lint candidate",`
    <small>${esc(row.path)} · ${esc(id)}</small>
    <div class="proposal"><span class="pill">${esc(row.stage)}</span><p>${esc(row.advice)}</p></div>
    ${fields.filter(([,value])=>value).map(([label,value])=>`<b>${esc(label)}</b><blockquote>${esc(value)}</blockquote>`).join("")}
    <h3>Commit evidence</h3>
    ${row.evidence.map(e=>`<details ${row.evidence.length===1?"open":""}><summary>${esc(e.kind)} · ${esc((e.commit||e.ref).slice(0,10))} · ${esc(e.result)}</summary>
      <pre>${esc(e.diff||"No target file diff available.")}${e.truncated?"\n… truncated":""}</pre>
      ${row.stage==="verify" && e.result==="replacement verified"?button("link-evidence","Review commit link…","link","border",[id,e.commit]):""}
    </details>`).join("")||'<p>No linked or matching commit yet.</p>'}
    ${proposalBody(row.rule)}
    ${command && /^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$/.test(id)?`<p>Local to this repository. Leaves CI unchanged.</p><pre>skill-ci review ${command} ${esc(id)}</pre>`:""}
    <p class="muted">For a broader rule, check other callers and exceptions. Test a violation and a valid alternative.</p>`,"diff");
}
function revise(id){
  const f=finding(id), old=thread(id);
  const original=f.recommendation.after;
  const prior=decisionMatches(f,old?.decision) && old.decision.edited_text;
  dialog("Edit proposal",`
    <small>${esc(f.path)}${f.line?" · Line "+f.line:""}</small>
    <p>${esc(f.recommendation.summary)}</p>
    <form>
      <label>Your wording<textarea name="wording" required rows="6"></textarea></label>
      <details><summary>Original proposal</summary><blockquote>${esc(original)}</blockquote></details>
      <p class="muted">Saves your wording in this discussion. The source file stays unchanged.</p>
      <div role="alert"></div>
      <div class="flex">${button("reset-proposal","Restore original")}${push}
        ${button("cancel","Cancel","","border")}<button type="submit" class="primary"></button></div>
    </form>`,"revision");
  const form=modal.querySelector("form"), input=form.elements.wording;
  const reset=form.querySelector("[data-act=reset-proposal]"), submit=form.querySelector("[type=submit]");
  const update=()=>{
    reset.disabled=input.value===original;
    submit.textContent=reset.disabled?"Accept original":"Accept with edits";
    submit.disabled=!input.value.trim();
  };
  input.value=prior||original;
  input.oninput=update;
  reset.onclick=()=>{input.value=original;update();input.focus();};
  update();
  input.focus();
  input.setSelectionRange(0,0);
  form.onsubmit=async e=>{
    e.preventDefault();
    submit.disabled=true;
    try{
      await save({action:"decision",id,choice:"accept",edited_text:input.value,etag:old?.etag});
      modal.close();
      notice("Wording saved. No source files changed.");
    }catch(e){form.querySelector('[role=alert]').textContent=e.message;update();}
  };
}
function edit(id,line,end=line){
  const old=thread(id), f=finding(id)||exception(id), source=old||f;
  const statuses=[["open","Open"],["resolved","Resolved"]];
  if(old?.exception)statuses.push(["keep-exception",resolvedException(old)?"Resolved exception":"Keep previous exception"]);
  if(f && !f.outside && !f.stale && !f.review_id && !resolvedException(old||{}))
    statuses.push(["exception",old?.exception?"Renew exception":"Resolve as exception"]);
  const choices=[];
  if(!old && line && end>line){
    for(let n=line;n<=end;n++){
      const value=current().columns[state.target][n-1];
      if(value?.trim())choices.push([String(n),n+" · "+value.slice(0,72)]);
    }
  }
  if(choices.length)line=Number(choices[0][0]);
  const text=source?.sr7_text ?? (line ? current().columns[state.target][line-1] : "");
  dialog(source?.rule_id?"Review "+source.rule_id:old?"Edit discussion":choices.length?"Comment on block":line?"Comment on line "+line:"Comment on file",
    `<small>${esc(source?.path||file)}</small>${text?`<blockquote>${esc(text)}</blockquote>`:""}
    ${f?.recommendation?`<p><b>Recommendation</b> · ${esc(f.recommendation.summary)}</p>`:""}
    <form>${choices.length?`<label>Source line<select name="sourceLine">${options(choices,String(line))}</select></label>`:""}<label>Comment<textarea name="body" ${old?.decision||old?.body===""?"":"required"}>${esc(old?.body)}</textarea></label>
    <label>Reply<textarea name="reply" placeholder="What did we decide, and why?">${esc(old?.reply)}</textarea></label>
    <label>Commits <small>Optional · space-separated hashes</small>
    <input name="commits" list="commits" autocomplete="off" value="${esc((old?.commits||[]).join(" "))}"></label>
    <datalist id="commits">${Object.entries(state.recent).map(([h,subject])=>`<option value="${esc(h.slice(0,10))}">${esc(subject)}</option>`).join("")}</datalist>
    <div role="alert"></div><div class="flex">${old?button("delete","Delete","","danger",id):""}${push}
    <select name="status" aria-label="Status">${options(statuses,old?.exception?"keep-exception":old?.status)}</select>
    <button type="submit" class="primary">Save</button></div></form>`);
  const form=modal.querySelector("form");
  if(choices.length)form.elements.sourceLine.onchange=()=>{
    line=Number(form.elements.sourceLine.value);
    modal.querySelector("blockquote").textContent=current().columns[state.target][line-1];
  };
  if(statuses.length>2)form.querySelector("[role=alert]").insertAdjacentHTML("beforebegin",
    '<p class="muted">An exception stays out of active advisories while this file and its direct callers stay unchanged.</p>');
  form.elements[old?.body?"reply":"body"].focus();
  form.onsubmit=async e=>{
    e.preventDefault();
    const fields=Object.fromEntries(new FormData(form));
    delete fields.sourceLine;
    fields.commits=fields.commits.split(/[,\s]+/).filter(Boolean);
    form.querySelector("[type=submit]").disabled=true;
    try{
      await save({action:"comment",path:file,line,id,etag:old?.etag,...fields});
      modal.close();
      notice("Discussion saved");
    }catch(e){ form.querySelector('[role=alert]').textContent=e.message; }
    finally{ form.querySelector("[type=submit]").disabled=false; }
  };
}
async function save(data){
  if(busy)throw Error("Wait for the current request to finish.");
  busy=true;
  try{
    const top=page.scrollTop,side=panel.scrollTop;
    const position={top,left:page.scrollLeft,unplaced:page.querySelector(".file-notes")?.open};
    const result=await api("/change",{},{...data,version:state.version});
    const panelOnly=tab==="files" && !preview && data.action==="comment" && thread(data.id) &&
      !finding(data.id) && result.version===state.version &&
      result.comments.length===state.comments.length &&
      result.comments.every((c,i)=>{
        const prior=state.comments[i];
        return c.id===prior.id && (c.id===data.id ? c.path===prior.path && c.line===prior.line && c.status===prior.status : c.etag===prior.etag);
      }) &&
      result.reviewed.length===reviewed.size && result.reviewed.every(read) &&
      result.candidates.filter(c=>c.stage==="eligible").length===eligible().length;
    Object.assign(state,result);
    if(data.action==="review"){
      const buttonRow=$("list").querySelector(".sel");
      const single=result.reviewed.length===reviewed.size+(data.checked?1:-1) &&
        result.reviewed.includes(data.path)===data.checked && result.reviewed.every(p=>read(p)||p===data.path);
      reviewed=new Set(state.reviewed);
      if(single && tab==="files" && !unreviewed && buttonRow && JSON.parse(buttonRow.dataset.value)===data.path){
        $("progress").querySelector("progress").value=reviewed.size;
        $("progress").querySelector("small").textContent=reviewed.size+" / "+Object.keys(state.files).length;
        if(data.checked)buttonRow.insertAdjacentHTML("beforeend",icon("check"));
        else buttonRow.querySelector(":scope > svg")?.remove();
      }else drawList();
      toolbar();
      return;
    }
    indexReview();
    if(panelOnly)drawPanel();
    else draw(position);
    if(tab!=="candidates")page.scrollTop=top;
    panel.scrollTop=side;
  }finally{busy=false;}
}
async function action(act,value){
  switch(act){
    case "menu":document.body.classList.toggle("menu");break;
    case "solo":case "all-sides":solo=act==="all-sides"||solo===Number(value)?-1:Number(value);drawPage();break;
    case "tab":openTab(value);break;
    case "pick":selectedCandidate=value;document.body.classList.remove("menu");draw();break;
    case "refine":refineCandidate(queue().find(c=>c.id===value));break;
    case "adopt":case "reject":case "reopen":case "withdraw":await decideCandidate(queue().find(c=>c.id===value),act);break;
    case "unread":unreviewed=!unreviewed;drawList();break;
    case "file":go(value);break;
    case "ref":go(...value);break;
    case "scroll":focusComment(value);break;
    case "prev-comment":stepComment(-1);break;
    case "next-comment":stepComment(1);break;
    case "jump":{const c=finding(value)||exception(value)||thread(value);go(c.path,c.line);break;}
    case "next":step(1);break;
    case "prev":step(-1);break;
    case "next-change":change(1);break;
    case "prev-change":change(-1);break;
    case "source":case "preview":preview=act==="preview";drawPage();break;
    case "compact":compact=!compact;drawPage();break;
    case "expand":compact=false;focus=Number(value);drawPage();break;
    case "refs":case "notes":case "warnings":case "close":
      drawer=drawer===act||act==="close"?"":act;toolbar();drawPanel(null);break;
    case "advisory":{
      const f=finding(value);
      selectedComment=null;
      drawer=showInNotes(f)?"notes":"warnings";toolbar();drawPanel(f.line,f.id);break;
    }
    case "line-notes":case "line-warnings":
      selectedComment=null;
      drawer=act==="line-warnings"?"warnings":"notes";toolbar();drawPanel(Number(value),null);break;
    case "preview-add":edit(null,...value.split(" ").map(Number));break;
    case "new":case "line":edit(null,Number(value)||null);break;
    case "resolve-comment":case "reopen-comment":{
      const status=act==="resolve-comment"?"resolved":"open";
      await save({action:"status",id:value,status,etag:thread(value).etag});
      notice(status==="resolved"?"Discussion resolved":"Discussion reopened");
      break;
    }
    case "edit":edit(value);break;
    case "revise":revise(value);break;
    case "candidate":{
      const row=queue().find(c=>c.id===value);
      if(!row){await candidate(value);break;}
      selectedCandidate=value;filter=row.stage;tab="candidates";drawer="";$("query").value="";draw();break;
    }
    case "link-evidence":{
      const [id,sha]=value;
      modal.close();
      edit(id);
      const commits=modal.querySelector("[name=commits]");
      commits.value=[...new Set([...(thread(id).commits||[]),sha])].join(" ");
      commits.focus();
      break;
    }
    case "accept":case "decline":case "clear":{
      await save({action:"decision",id:value,choice:act,etag:thread(value)?.etag});
      notice(act==="clear"?"Decision removed":"Decision saved. No source files changed.");
      break;
    }
    case "delete":
      if(confirm("Delete this discussion and its reply?")){
        await save({action:"delete",id:value,etag:thread(value).etag});modal.close();
      }
      break;
    case "cancel":modal.close();break;
    case "commit":{
      const {diff,truncated}=await api("/details",{commit:value});
      dialog("Commit "+value.slice(0,10),"<pre>"+esc(diff)+(truncated?"\\n… truncated":"")+"</pre>","diff");break;
    }
    case "review":{
      const after=visible[visible.indexOf(file)+1], checked=!read(file);
      await save({action:"review",path:file,checked});
      if(checked&&unreviewed&&after)go(after);
      else notice(checked?"Reviewed this version":"Reopened for review");
      break;
    }
  }
}
document.addEventListener("click", e=>{
  const btn=e.target.closest("[data-act]");
  if(!btn)return;
  const value=JSON.parse(btn.dataset.value);
  if(btn.dataset.act==="context"){
    const f=finding(value);
    const block=btn.closest(".excerpt");
    const top=block.querySelector(".hit").getBoundingClientRect().top;
    const area=btn.closest("#panel,#page");
    const parent=block.closest(".thread");
    block.outerHTML=context(f,Number(block.dataset.radius)+3);
    area.scrollTop+=parent.querySelector(".hit").getBoundingClientRect().top-top;
    return;
  }
  action(btn.dataset.act,value).catch(e=>notice(e.message));
});
document.addEventListener("change",e=>{
  if(!e.target.matches(".comment-filter select"))return;
  const container=e.target.closest("aside, #panel");
  commentFilter=e.target.value;
  indexReview();
  draw({top:page.scrollTop,left:page.scrollLeft,unplaced:page.querySelector(".file-notes")?.open});
  if(tab==="files" && filter==="noted" && visible.length && !visible.includes(file))go(visible[0]);
  container.querySelector(".comment-filter select")?.focus({preventScroll:true});
});
$("query").oninput=()=>{drawList();if(tab!=="files")drawPage();};
$("profiles").onchange=e=>load(e.target.value);
$("refresh").insertAdjacentHTML("afterbegin",icon("refresh"));
$("refresh").onclick=()=>load(state?.name,true);
$("search").firstElementChild.innerHTML=icon("find");
$("export").onclick=()=>{
  const a=document.createElement("a");
  const clean=state.comments.map(({etag,line,...rest})=>rest);
  a.href=URL.createObjectURL(new Blob([JSON.stringify(clean,null,2)],{type:"application/json"}));
  a.download="review-comments.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
};
$("help").onclick=()=>dialog("Review shortcuts",`<p>Click a target line number to start a discussion. A filled number opens its comments. In Preview, use the plus beside a block to add a comment or Edit on a comment to change it.</p>
  <p>File dots follow pane order, skipping the base. Gold means changed, green means new, gray means identical and a dashed ring means missing. Hover over a dot for the source and base.</p>
  <p>Use Comments in Files or Discussions to show all, open (blue) or resolved (green) comments. An open comment takes priority on a shared line. Export includes every discussion.</p>
  <p>Lint candidates counts proposals ready for review. Use Needs design to draft a rule from verified evidence. Approval saves an implementation proposal. Reject sets it aside. Use the status filter to revisit decisions.</p>
  <p>Amber markers open advisories in the diff and preview. Accept or decline a recommendation to record your decision in its discussion. You can undo it or add a comment. To hide a reviewed warning, edit its discussion and choose Resolve as exception. Check Resolved exceptions to see the watched files.</p>
  <p><kbd>/</kbd> Search files and text &nbsp; <kbd>j</kbd> <kbd>k</kbd> Next or previous file</p>
  <p><kbd>]</kbd> Next open comment &nbsp; <kbd>[</kbd> Previous open comment. Wraps within the filtered Files or Discussions list.</p>
  <p><kbd>n</kbd> <kbd>p</kbd> Next or previous block &nbsp; <kbd>v</kbd> Preview</p>
  <p><kbd>r</kbd> Toggle reviewed &nbsp; <kbd>c</kbd> Comment &nbsp; <kbd>Esc</kbd> Close</p>
  <p>Green marks additions. Yellow marks edits. Red marks lines absent from another source. Stripes indicate a gap.</p>
  <p>Rebuild / reload rereads the compared files, local comments and saved advisory scan. It leaves the repository unchanged.</p>`);
document.onkeydown=e=>{
  if(e.key==="Escape"){if(!modal.open && drawer){drawer="";drawPanel();toolbar();}document.body.classList.remove("menu");return;}
  if(!state||modal.open||e.metaKey||e.altKey||e.ctrlKey||/INPUT|TEXTAREA|SELECT/.test(e.target.tagName))return;
  if((tab==="files" || tab==="chat") && (e.key==="]" || e.key==="[")){
    e.preventDefault();
    return stepComment(e.key==="]"?1:-1);
  }
  if(e.key==="/"){e.preventDefault();document.body.classList.add("menu");$("query").focus();}
  if(e.key==="?")$("help").click();
  const act={j:"next",k:"prev",n:"next-change",p:"prev-change",c:"new",r:"review",v:preview?"source":"preview"}[e.key];
  if(tab==="files"&&current()&&act)action(act,"").catch(e=>notice(e.message));
};
load(params.get("profile"));
