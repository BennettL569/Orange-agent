-- Orange's Word filter, run after citeproc by pandoc -L word_filter.lua.
local MIME = {png="image/png", jpg="image/jpeg", jpeg="image/jpeg"}
local stringify = pandoc.utils.stringify
local fix_etal, chinese = false, false

local function latin(s) return s:match("[A-Za-z][%.,]?$") ~= nil end
local function first_cp(s) return s ~= "" and utf8.codepoint(s, 1) or 0 end
local function last_cp(s) local o = s ~= "" and utf8.offset(s, -1); return o and utf8.codepoint(s, o) or 0 end
local function wide(cp)
  return (cp >= 0x2E80 and cp <= 0x9FFF) or (cp >= 0xF900 and cp <= 0xFAFF) or (cp >= 0xFF00 and cp <= 0xFF60)
    or (cp >= 0x20000 and cp <= 0x3FFFF)
    or (chinese and (cp == 0x2014 or cp == 0x2026 or (cp >= 0x2018 and cp <= 0x201D))) -- — … ‘ ’ “ ” of both scripts
end

-- A source line break between wide characters is not a word-separating space.
local function join_lines(inlines)
  local out = pandoc.List()
  for i, x in ipairs(inlines) do
    local before = i - 1
    while inlines[before] and (inlines[before].t == "Note" or inlines[before].t == "Span") and stringify(inlines[before]) == "" do
      before = before - 1 -- a footnote mark or the target of a link
    end
    if x.t == "SoftBreak" and inlines[before] and inlines[i+1]
       and wide(last_cp(stringify(inlines[before]))) and wide(first_cp(stringify(inlines[i+1]))) then
    else out:insert(x) end
  end
  return out
end

-- Citeproc uses one locale for every item; the bundled GB/T styles need each name's own script.
local function etal(inlines, bib)
  local out, prev, i = pandoc.List(), nil, 1
  while i <= #inlines do
    local x, step = inlines[i], 1
    if x.t == "Str" then
      local zh = x.text:match("^等(.*)$")
      if zh and prev and latin(prev) then
        x = pandoc.Str((zh:sub(1,1) == "." and "et al" or "et al.") .. zh)
      elseif x.text == "et" and prev and wide(last_cp((prev:gsub("[,.]+$", "")))) then
        local sp, al = inlines[i+1], inlines[i+2]
        local tail = sp and al and sp.t == "Space" and al.t == "Str" and al.text:match("^al%.?(.*)$")
        if tail then x = pandoc.Str("等" .. ((bib and tail == "") and "." or tail)); step = 3 end
      end
      prev = x.text
    end
    out:insert(x); i = i + step
  end
  return out
end

-- "sec. 3" in a citation does not break, as in the PDF.
local function tied(inlines)
  for i = 2, #inlines - 1 do
    local label, number = inlines[i-1], inlines[i+1]
    if inlines[i].t == "Space" and label.t == "Str" and number.t == "Str" and number.text:match("^%d")
       and label.text:match("^%(?%a+%.$") and label.text ~= "al." then inlines[i] = pandoc.Str("\u{a0}") end
  end
  return inlines
end

-- --sandbox blocks ordinary image reads, but this filter may add only Orange's numbered figures.
local function image(img)
  local ext = img.src:match("^fig%-%d+%.(%a+)$")
  local f = ext and MIME[ext] and io.open(img.src, "rb")
  if f then pandoc.mediabag.insert(img.src, MIME[ext], f:read("a")); f:close() end
end

-- Word repairs a file that holds a table without rows: only its title stays.
local function table_with_rows(t)
  local rows = #t.head.rows + #t.foot.rows
  for _, body in ipairs(t.bodies) do rows = rows + #body.head + #body.body end
  if rows == 0 then return t.caption.long end
end

local function figure_with_content(f)
  local shown = stringify(f.content):match("%S") ~= nil
  pandoc.Div(f.content):walk{Image=function() shown = true end, Table=function() shown = true end}
  if not shown then return f.caption.long end
end

-- a caption that is a paragraph of its own, that of a part below its table, and the notes below a table (wordtex.py)
local STYLES = {orangecaption="Table Caption", orangebelow="Image Caption", orangenote="Table Note"}
local function styled(div)
  for class, style in pairs(STYLES) do
    if div.classes:includes(class) then return pandoc.Div(div.content, {["custom-style"]=style}) end
  end
end

function Pandoc(doc)
  fix_etal = doc.meta["orange-etal"] ~= nil
  chinese = stringify(doc.meta.lang or ""):match("^zh") ~= nil
  local refs, rest, blocks = nil, pandoc.List(), pandoc.List()
  for _, b in ipairs(doc.blocks) do
    if b.t == "Div" and b.identifier == "refs" then refs = fix_etal and pandoc.walk_block(b, {Inlines=function(x) return etal(x, true) end}) or b
    else rest:insert(b) end
  end
  for _, b in ipairs(rest) do
    if b.t == "Div" and b.identifier == "orange-refs" then
      if refs then blocks:insert(refs); refs = nil end
    else blocks:insert(b) end
  end
  if refs then blocks:insert(refs) end
  -- These metadata values can contain local style and bibliography paths; do not put them in docProps.
  for _, k in ipairs{"orange-etal","csl","bibliography","link-citations","reference-section-title","nocite"} do doc.meta[k] = nil end
  local d = pandoc.Pandoc(blocks, doc.meta):walk{Inlines=join_lines}
  d = d:walk{Table=table_with_rows, Figure=figure_with_content, Div=styled, Image=image, Cite=function(c) return pandoc.walk_inline(c, {Inlines=function(x) return tied(fix_etal and etal(x, false) or x) end}) end}
  -- a link into a part that pandoc skipped is text
  local targets = {}
  local function target(x) targets["#" .. x.identifier] = true end
  d:walk{Span=target, Div=target, Header=target, Figure=target, Table=target, Code=target, CodeBlock=target, Image=target}
  return d:walk{Link=function(l) if l.target:sub(1, 1) == "#" and not targets[l.target] then return l.content end end}
end
