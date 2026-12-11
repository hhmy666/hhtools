const groups=[
  ['先选任务',[
    ['start','我该从哪里开始','根据这批模板要保留的部分选择入口。',[
      ['局部搬牌','想保留原关骨架、改变第一眼看到的外轮廓和高亮牌，选择左侧「局部搬牌」。每个候选都要通过局部改动的差异门槛。'],
      ['重排各层与塔','要显著改变底座、层面积或塔布局，选择「重排各层与塔」。先点选要保留的普通牌，再为其余部分设置目标。'],
      ['从零构造','需要一批新阵型时，直接设置 A/B 张数、非塔层数、塔和对称方式。此入口没有原模板，结果可继续精修。'],
      ['Tile 放大模板修改','已有模板需要缩小占用范围时，在此入口批量导入。每份模板产生一个可编辑结果。']]],
    ['crop','Tile 放大模板修改','整副牌外沿最多占 12 × 14 个间隔。相邻两个网格点之间算一个间隔。',[
      ['一键处理','输入多个模板 ID 或上传多个文件，在确认表中查看阵型和原宽高，勾选本次需要的模板，再点击「一键处理」。点击缩略图可用滑杆逐层预览，勾选「仅看当前层」可单独检查这一层。受保护牌导致超限时，结果列表会保留原模板并标记「待人工处理」。点标签可查超限方向、受保护牌的牌型和坐标，点「去编辑」可修改其余牌并保存草稿。'],
      ['放大倍率','结果按参考目标 14 列和标准棋盘可用尺寸测算。实际关卡须开启放大，牌面大小还受屏幕可用高度影响。'],
      ['裁减方式','普通牌占 2 × 2 个间隔。塔底第一张占一个牌面，每多叠一张，向其朝向多伸出 0.2 个间隔。所有层和塔的最外沿一起量，横向最多 12，纵向最多 14。虚线框提供尺寸参照。向下塔还须满足客户端的高度目标，塔头 Y + 1 + 0.2 × 张数最多为 16。工具比较原方向、整盘旋转、非塔区和塔区分别旋转，也可以固定塔头只改朝向。也会尝试整排塔靠近非塔区，或逐座转向并移到空位。原本成排的塔优先在非塔区一侧等距排开，成对的塔优先镜像。两种高度的塔各有偶数座时，还可以把矮塔放左侧、高塔放右侧，上下对称。在等距成排的摆法中，优先保全所有牌和整座塔。需要取舍时，为排齐塔最多比自由摆放多削 3 张。固定图案随牌移动，超出范围时也可裁去。可从塔顶逐张削，余下一张时整塔移除。'],
      ['审查和精修','处理结果与导出共用一张表，每个模板占一行，可对照原新缩略图，查看自动删牌数、旋转方向和前后模板宽高。每个结果均可点击「去编辑」，包括无需删牌及已满足导出条件的模板。点击首位的导出状态可查看成组差额和结构提示。A、B 或总张数未成组时，补牌、删牌或改型后保存。'],
      ['批量居中新模板','机器处理后保留模板的位置。如需居中，在当前批次勾选尺寸合格、可整体平移的模板，再点「批量居中新模板」。牌数尚未成组也能先居中，补齐并通过校验后即可导出。工具按普通牌和展开塔的整体外框平移，取画布中心附近的合法位置；已居中项跳过。可折叠进度，展开查看当前模板、跳过数或失败原因。全部处理并刷新后显示 100%。「已居中」「已旋转」「已削牌」可同时出现。'],
      ['保存和导出','保存前复核模板尺寸、已填写的目标列数限制、向下塔底边、A/B 和总牌数各自三张成组，以及每座保留塔至少两张。悬空、全遮盖仅作结构提示。保存后此行更新到新版本。勾选合格结果后，在表格下方核对文件名并导出。']]],
    ['import','准备输入与目录','按模板 ID 从仓库读取，或上传本地文件。',[
      ['输入模板 ID','在「输入模板 ID」中每行粘贴一个，如 hr0029、n6222。工具按 ID 查找对应的 _m.bytes。点击「解析模板」后，使用本次成功解析的模板进入配置。同一批中内容相同的文件会合并。'],
      ['上传模板文件','切换至文件页，选择或拖入一批 _m.bytes。点击「解析模板」后，本次成功上传的模板直接进入配置。生成任务和阵型对照使用这些只读快照。'],
      ['找不到模板','在设置中选择实际存放模板的目录，也可手动输入绝对路径。确认文件名包含 _m.bytes，文件内部具有模板 ID。']]]
  ]],
  ['完成一次生成',[
    ['config','配置成品方案','先设整批规则，在源模板清单选中需要单独处理的模板。',[
      ['检查原模板','查看 A/B 数量、塔内张数、非塔层数和阵型。切换显示层可检查底座和中间层；层号从 1 开始。'],
      ['只补普通 B','在有源模板的入口，把数量方式设为「只增删普通 A/B」。A 保持，B 相对原模板增加 18；塔相关参数沿用源值。生成后分别核对塔内、塔外 A/B。'],
      ['塔占比','塔内 Tile 数除以总 Tile 数。只补塔外 B 也会降低比例。选择「指定值」时按目标折算整数张，选择「指定区间」时按成品实际占比验收，下限含、上限不含，可只填一端。'],
      ['塔生成区域','在九宫格勾选塔位，可多选。只勾「下」时所有塔连同展开的牌面均位于下半区。勾「上、下、左、右、中」并指定 5 座塔时，四边各一座，中央一座。混合选区可分别设置中心塔和外围塔的展开方向。例如只勾「上」和「中」时，中心塔可向左，上方塔可向上或向下。外围选「自动镜像」可交给工具决定，指定方向时其对称伙伴随塔位镜像。旧配置沿用已保存的方向关系。'],
      ['沿非塔外圈摆塔','需要让外围塔围在普通牌外侧时，勾选塔位下方的「沿非塔外圈摆塔」。从上往下看，拉紧一条线围住所有层的非塔牌，外围塔的整叠展开牌面须在线外。环形中空和分组之间的空隙都在线内。勾选「中」时，中心区域的塔可以在线内；自动选区时所有塔都需在线外。此项默认关闭，只选「中」时无需设置。'],
      ['外围一圈','非塔区域风格选「外围一圈」，从全部层看，非塔牌围成一圈且中心留空。指定底座至少 16 格（4 张牌）。中心对称时，每层都要成对留出环心，底座面积须为 8 的倍数；左右或上下对称时，可用 20 格底座。要在空心处建塔，可在塔生成区域勾「中」。'],
      ['分散成 N 组','选择横向并排、纵向并排、四角或上下左右。各组牌量可以自动分配或指定。横排三组并选左右对称时，左右两组共用一个张数，中间组单填。各组张数之和应等于非塔总张数，各组须在同一种摆法里同时放得下，组间要留出空隙。每组至少分到一张底牌（4 格），镜像成对的组分到相同张数；例如横排三组至少需要 12 格底座。'],
      ['自定义配置','可保存、载入、重命名或删除当前模式的配置。一次勾选多份同模式配置可对当前模板分批生成，任务队列显示各批对应的配置名。'],
      ['并行工作进程','在本批配置中默认选「自动」，多批共享本机计算资源。需要给其他任务留算力时，可以限制这一批同时运行的进程数。'],
      ['全部源牌受保护','例如 54/54 张均为固定图案时，原牌量下没有可重新摆放的牌。可增加普通 A/B 并留出空间，或更换源模板。'],
      ['逐源锁定','B 模式选中模板，点击要保留的普通牌；上层遮住目标时切换到该层。锁定只对应这一份源快照。'],
      ['逐层面积','整盘宽高包括展开的塔，按半格向上取整。可见面积以半格网格的小方格为单位，一张完整普通牌占 4 格，上层覆盖的部分扣除。为需调整的层设置相对增减；若需保留底座既有落点，可锁定底层牌。'],
      ['验证变化','A 默认要求外轮廓差至少 15%、高亮变化至少 4 个位置、后续揭露差至少 5%；B 另查底座、多个层面、层数、塔布局的组合变化。宽高和分层相对目标在候选完成后再验一次。']]],
    ['progress','运行生成与续搜','先看任务状态和每个来源的原因，再决定继续搜索或调整参数。',[
      ['运行中','生成和校验在本机后台执行。可离开进度页去创建另一批，从任务记录回到原批次。保持启动器的本地服务运行。'],
      ['生成成功','正在查看的任务找齐候选后，会直接打开该批候选列表。在其他页面工作时可按原流程继续。'],
      ['暂停与终止','排塔搜索中也可暂停。已入库的结果保留，继续后从被中断的模板重新计算。终止停止当前批次的后续搜索，已入库候选仍可查看和导出。'],
      ['参数冲突','例如 0 座塔配 18 张塔牌，无论换多少种子都无法满足。把塔牌改为 0 或指定可容纳这些牌的塔数。'],
      ['十几个候选没找满','先查看缺额来源。参数可行、预算耗尽时可以续搜；若多次卡在相同面积或锁定条件，回到方案调整该源。已找到的候选可先选用。'],
      ['重新创建任务','使用前一份配置创建新任务可再次搜索；重新生成时可将原批所有候选和本轮结果放在一起挑选、导出；只看本轮时仍可在任务记录找到原批。每次自动生成都会经过本机历史去重。']]],
    ['review','选择与对比候选','先按来源分组浏览，再查看差异大的候选。',[
      ['快速筛选','先看候选卡的轮廓、高亮与层面变化，再看牌量、塔占比是否符合目标。翻组查看同源的其他候选，切换来源可继续处理下一项。'],
      ['阵型对比','原、新棋盘使用相同坐标。拖动层级滑杆同时扫两张图；只看当前层可以直接比较底座或某个中间层。'],
      ['核对生成结果','在候选卡内展开生成与验收明细，或在验证导出时集中核对塔占比、A/B 变化及新旧缩略图。进入阵型对比可标记变化牌并展开坐标明细。打开「修改参数」后可返回原列表，已改参数时可保留原勾选、清除本批勾选或继续修改。']]],
    ['edit','精修与定位问题','点击「去编辑」修改新模板；原模板可点选查看承接关系。',[
      ['高亮与遮盖','浅色牌表示当前显示范围内完全无遮盖；灰色牌有遮挡。点击牌可看坐标、层号、下层承接 Tile 序号和每张压盖的面积。'],
      ['悬空与全遮盖','红框标记同一坐标上构成全遮盖的两张非塔牌。隔层时，中间有牌面相交就解除这对全遮盖。蓝框标记在紧邻下层没有牌面承接的牌。点「定位全遮盖」或「定位悬空」会切到问题层，显示模板和坐标；再次点击可查看下一张。结构提示可随成品保留。'],
      ['操作笔刷','左键放牌，右键删牌，Q/E 切换 A/B。指定层时直接点击已有牌即可改型；无限制时左键叠牌、Shift + 左键改型。'],
      ['试玩当前候选','在候选详情或精修中打开试玩。点击亮牌进入背包，同图案三张自动消除。撤回将最近一张牌移入整理区，弹簧最多退三张，抓钩最多抓三张亮牌。点击整理区里的牌可重新入包。磁铁帮助凑齐同图案牌组，洗牌重排剩余牌面。每局可用一次「背包+1」扩至八格。可切换全屏，重新试玩会恢复七格及原始牌面，返回后继续编辑草稿。'],
      ['继续精修','层级栏可删除本层或本层以上的牌。工具栏支持整体平移、旋转、左右镜像、居中和撤销。保存按钮旁显示成组差额和复验结果，失败可在原草稿继续修改。改回已有版本时直接复用。用上、下一候选连续精修。']]],
    ['export','验证与导出','确认原、新模板的变化和本次文件名，再交付。',[
      ['改前改后','明细中核对原模板 ID、新模板 ID、塔占比、A/B 与总量。需要定位具体改动时打开阵型对比。'],
      ['命名规则','有源模板默认 new{原模板ID}，如 newhr0029；从零构造默认 new。也可输入固定名称；每个新名称最多 180 个英文字母或数字；代入的旧 ID 会去掉符号。已导入、历史扫描登记的模板都按文件内部 ID 占名；例如历史库已有 n6226，候选命名为 n6226 时顺延为 n6226v2。不同候选在单文件下载、ZIP 和目录导出之间重名时顺延 v2、v3，文件名与内部 ID 同步。'],
      ['预览与交付','在设置中维护默认目录与命名，本次导出也可调整。在导出页保存精修会用新版替换清单里的旧版。进入导出页时清单默认全选，可在表头全选或逐项取消、勾回。预览、写入与 ZIP 均以当前勾选为准。模板文件在输出目录，交付清单在 manifest 子目录。ZIP 沿用相同结构。写入成功后可在弹窗中打开输出目录。'],
      ['同步到模板库','在导出模板下方展开「同步到模板库」，选择模板仓、Tile 仓或两个目标。点击「预览同步」逐个核对路径。确认后新增缺少的文件，跳过内容相同的文件。同名且内容不同时，默认跳过，需要替换时勾选「备份并替换」后再确认。同步结果中可查看备份路径。同步到 Tile 仓的模板可在关卡编辑器内验证。']]]
  ]],
  ['规则与排查',[
    ['rules','安全区与揭露差异','用结构证据复核候选的落点和变化幅度。',[
      ['神奇画笔','进入编辑后点「神奇画笔」，在新模板上拖刷，可分几次选中多张牌，Shift 拖刷可移出。默认刷选轨迹下各层的牌；勾选「仅看当前层」后只刷该层非塔牌。刷到塔的任一层都会选中整座塔。用方向键或平移按钮移动选区，用旋转按钮绕选区中心转 90°，也可以点「拖动选区」直接拖放。每次移动或旋转均可撤销。'],
      ['新建塔','去编辑后选 A 或 B，再点塔底座的方向箭头，在画布空位放置一座两张牌的塔。切回 A/B 笔刷可继续向上叠牌。可撤销、重做。'],
      ['安全区','新增或搬移的牌锚点限定在 X=2–14、Y=2–16。源模板已有的区外落点需满足继承条件。全盘还会检查边界、支撑、塔展开、对称和居中。'],
      ['底层孤立牌','塔外的底层普通 A/B 至少要与一张上层普通牌有面积重叠。只接触边或角的底牌无法参与堆叠。自动生成会拦截，精修时可查看提示后保存。'],
      ['塔的堆叠','可以无塔。仅一座塔至少 4 层，两座塔每座至少 3 层，三座及以上每座至少 2 层。降低占比时，允许自动减少塔数；指定的塔数与牌量冲突时需要调整参数。'],
      ['揭露差异','逐轮同时移除当前所有可点牌，比较第二轮起露出的普通牌和塔牌。它衡量棋盘几何造成的揭露变化，玩家实际难度需要另行验证。'],
      ['跨批重复','每个合格结果登记几何指纹。只改名称、编号、旋转、镜像或平移仍会识别为同款；历史目录可以补登记。手工精修按成品内容查重：同阵型可调整 A/B 分布，牌面和塔等内容完全相同时，导出预览会列出匹配的历史文件。本工具成功下载或导出的成品会自动登记；Tile 放大结果会在列表标出已交付的相同成品，勾选其余候选可继续导出。同一候选可按原 ID 重试。']]],
    ['settings','目录、命名与并发','设置在本机保存；调整后继续用于后续任务。',[
      ['仓库与导出目录','模板仓库目录用于按 ID 导入和同步成品。Tile 关卡编辑器使用 Tile/Assets/Resources/TileMatchLevelData，可选模板目录或对应仓库根目录。默认同步目标用于预选导出页复选框。普通目录导出仍使用默认导出目录或本次填写的路径。'],
      ['默认命名','不同入口可以设置各自的默认命名。在导出前用规则预览核对实际 ID，并检查重名后的版本尾缀。'],
      ['历史模板登记','默认使用本工具旁的「输出模板」目录。可同时选择模板仓库、过往输出等多个目录，扫描其子目录内的 .bytes。查看重复文件的来源、读取错误和登记数量。新增外部文件后再次扫描。']]],
    ['trouble','按现象排错','从相应结果和来源入手。',[
      ['下层牌点不到','将滑杆移到目标层，必要时勾选仅看当前层，再点目标牌。'],
      ['修改没有保存','保存失败会保留草稿。查看 A、B 各自还差几张成组，补齐后可再次保存。原生成方案锁定的普通牌可在精修中调整，含特殊属性的来源牌保留原位。'],
      ['两批候选越跑越少','同源历史和近似过滤都会缩小可选空间。扩大允许的外形、层或塔布局范围；若目标间冲突，增加搜索预算也无法解决。']]]
  ]]
];
export function showGuide(context='start'){
  let dialog=document.querySelector('#help-dialog');
  if(!dialog){dialog=document.createElement('dialog');dialog.id='help-dialog';document.body.append(dialog);}
  dialog.className='guide-dialog';dialog.setAttribute('aria-labelledby','guide-title');
  dialog.innerHTML='<header class="guide-head"><div><h2 id="guide-title">使用说明</h2><p>按任务过程查看操作、选择依据与验收标准。</p><small id="guide-location"></small></div><div class="guide-search"><input type="search" id="guide-search" aria-label="搜索使用说明" placeholder="搜索使用说明"><button type="button" aria-label="关闭使用说明" id="guide-close">×</button></div></header><div class="guide-layout"><nav aria-label="说明目录"></nav><div class="guide-body" tabindex="0"></div></div>';
  const nav=dialog.querySelector('nav'),body=dialog.querySelector('.guide-body'),search=dialog.querySelector('input'),location=dialog.querySelector('#guide-location');
  const sections=groups.flatMap(([,items])=>items);
  let current=sections.some(([key])=>key===context)?context:'start';
  let visible=[];
  function activate(key){
    const chapter=visible.find(ch=>ch.key===key);
    if(!chapter)return;
    current=key;
    for(const entry of visible)entry.link.setAttribute('aria-current',entry===chapter?'location':'false');
    location.textContent=(search.value.trim()?'找到 '+visible.length+' 个章节　':'当前章节　')+chapter.group+' / '+chapter.link.textContent;
    const link=chapter.link.getBoundingClientRect(),frame=nav.getBoundingClientRect();
    if(link.top<frame.top)nav.scrollTop+=link.top-frame.top;
    else if(link.bottom>frame.bottom)nav.scrollTop+=link.bottom-frame.bottom;
    if(link.left<frame.left)nav.scrollLeft+=link.left-frame.left;
    else if(link.right>frame.right)nav.scrollLeft+=link.right-frame.right;
  }
  function jump(key){
    const chapter=visible.find(ch=>ch.key===key);
    if(!chapter)return;
    body.scrollTop+=chapter.section.getBoundingClientRect().top-body.getBoundingClientRect().top;
    activate(key);
  }
  function draw(query=''){
    const q=query.trim().toLowerCase();
    visible=[];nav.replaceChildren();body.replaceChildren();
    for(const [group,chapters] of groups){
      const matches=chapters.filter(ch=>ch.flat(Infinity).join(' ').toLowerCase().includes(q));
      if(!matches.length)continue;
      const title=document.createElement('h3');title.textContent=group;nav.append(title);
      for(const [key,label,description,rows] of matches){
        const link=document.createElement('button');link.type='button';link.textContent=label;
        link.dataset.section=key;link.onclick=()=>jump(key);nav.append(link);
        const section=document.createElement('section');section.dataset.chapter=key;
        const kicker=document.createElement('span'),h=document.createElement('h3'),p=document.createElement('p'),dl=document.createElement('dl');
        kicker.className='guide-kicker';kicker.textContent=group;h.textContent=label;p.textContent=description;
        for(const [term,copy] of rows){
          const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=term;dd.textContent=copy;dl.append(dt,dd);
        }
        section.append(kicker,h,p,dl);body.append(section);visible.push({key,link,group,section});
      }
    }
    if(!visible.length){location.textContent='找到 0 个章节';body.textContent='没有找到对应说明，可以试试「普通 B」「悬空」或「目录」。';return;}
    jump(visible.some(ch=>ch.key===current)?current:visible[0].key);
  }
  body.onscroll=()=>{
    if(!visible.length)return;
    const edge=body.getBoundingClientRect().top+64;
    const chapter=visible.findLast(ch=>ch.section.getBoundingClientRect().top<=edge)||visible[0];
    if(chapter.key!==current)activate(chapter.key);
  };
  dialog.querySelector('#guide-close').onclick=()=>dialog.close();search.oninput=()=>draw(search.value);
  if(!dialog.open)dialog.showModal();draw();search.focus();
  dialog.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();e.stopPropagation();dialog.close();}};
}
