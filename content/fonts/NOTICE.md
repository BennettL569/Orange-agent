# Third-party data in `content/fonts/`

## `OrangeChartSans.pfb` — a part of TeX Gyre Heros Regular (GUST Font License)

The font that Orange embeds in the charts it draws. It is a **modified copy** of **TeX Gyre Heros Regular 2.004**
by Bogusław Jackowski and Janusz M. Nowacki (GUST), made by `scripts/build_chart_font.py`:

- only the 95 printable ASCII characters (32 to 126) are kept; their shapes and widths are unchanged;
- the font has a new name, as its license requests, and a comment in the file says what it comes from.

Please do not ask the authors of TeX Gyre for help with this copy. The original is at
<https://www.gust.org.pl/projects/e-foundry/tex-gyre/heros> and in every TeX Live (`fonts/type1/public/tex-gyre/qhvr.pfb`).

| File | SHA-256 |
|---|---|
| `qhvr.pfb` (original) | `df26dfd6987c9b6a1df471179bc8db08c90acf7d515045c8bd23e0980d2ab9a3` |
| `OrangeChartSans.pfb` | `b716cc8d856d995a81c88f17133cb14938018f949df0df96ac20ce2b75a832c8` |

Both are distributed under the GUST Font License, which is the LaTeX Project Public License 1.3c or later
(<https://www.latex-project.org/lppl.txt>) with a request about names:

```
% This is a preliminary version (2006-09-30), barring acceptance from
% the LaTeX Project Team and other feedback, of the GUST Font License.
% (GUST is the Polish TeX Users Group, http://www.gust.org.pl)
%
% For the most recent version of this license see
% http://www.gust.org.pl/fonts/licenses/GUST-FONT-LICENSE.txt
% or
% http://tug.org/fonts/licenses/GUST-FONT-LICENSE.txt
%
% This work may be distributed and/or modified under the conditions
% of the LaTeX Project Public License, either version 1.3c of this
% license or (at your option) any later version.
% 
% Please also observe the following clause:
% 1) it is requested, but not legally required, that derived works be
%    distributed only after changing the names of the fonts comprising this
%    work and given in an accompanying "manifest", and that the
%    files comprising the Work, as listed in the manifest, also be given
%    new names. Any exceptions to this request are also given in the
%    manifest.
%    
%    We recommend the manifest be given in a separate file named
%    MANIFEST-<fontid>.txt, where <fontid> is some unique identification
%    of the font family. If a separate "readme" file accompanies the Work, 
%    we recommend a name of the form README-<fontid>.txt.
%
% The latest version of the LaTeX Project Public License is in
% http://www.latex-project.org/lppl.txt and version 1.3c or later
% is part of all distributions of LaTeX version 2006/05/20 or later.
```
