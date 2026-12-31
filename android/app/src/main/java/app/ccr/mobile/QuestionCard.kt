package app.ccr.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.animation.*
import androidx.compose.animation.core.tween
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Icon
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.*
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.*
import com.composables.icons.lucide.*

@Composable fun QuestionLayer(s: CompanionState, keyboard: Boolean) {
    val current = s.openAsk.takeIf { s.showingQuestion }
    val focus = LocalFocusManager.current
    val chrome = LocalChrome.current
    val density = LocalDensity.current
    var draft by remember(s.openAsk.str("ask_id")) { mutableStateOf("") }
    fun fold() {
        focus.clearFocus()
        if (!keyboard && current != null) s.foldedAskId = current.str("ask_id")
    }
    BackHandler(current != null, onBack = ::fold)
    AnimatedContent(current, contentKey={ it?.str("ask_id") }, label="提问卡片",
        transitionSpec={ fadeIn(tween(195)) togetherWith fadeOut(tween(145)) }) { card ->
        Box(Modifier.fillMaxSize(), contentAlignment=Alignment.BottomCenter) {
            if (card == null) return@Box
            val dark = Paper.luminance() < .5f
            val scrim = Color.Black.copy(alpha = if (dark) .32f else .12f)
            Box(Modifier.matchParentSize().background(scrim)
                .pointerInput(keyboard,card) { detectTapGestures { fold() } })
            Box(Modifier.windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.ime))
                .statusBarsPadding().padding(start=14.dp,end=14.dp,top=8.dp,bottom=if (keyboard) 8.dp else 66.dp)
                .widthIn(max=500.dp).fillMaxWidth()
                .animateEnterExit(enter=slideInVertically(tween(240)) { it/5 },
                    exit=slideOutVertically(tween(155)) { it/6 })
                .onSizeChanged { chrome.questionHeight = with(density) { it.height.toDp() } }
                .semantics { paneTitle = "提问" }
                // Empty space on the card must not pass taps through to the scrim.
                .pointerInput(Unit) { detectTapGestures { focus.clearFocus() } }) {
                QuestionCard(s,card,dark,draft) { draft = it }
            }
        }
    }
}

@Composable private fun QuestionCard(s: CompanionState, card: Obj, dark: Boolean,
                                     draft: String, change: (String) -> Unit) {
    val surface = if (dark) Color(0xFF30272C) else Color(0xFFFFFAF9)
    val rose = if (dark) Color(0xFFE4A6BB) else Color(0xFFAC556F)
    val stroke = rose.copy(alpha=.13f)
    val shadow = Color(0xFF9F6575)
    val shape = RoundedCornerShape(22.dp)
    val ready = s.showingQuestion && s.canAct && !s.reading && s.openAsk.str("ask_id") == card.str("ask_id")
    val send = ready && draft.isNotBlank()
    Column(Modifier.fillMaxWidth().shadow(14.dp,shape,ambientColor=shadow,spotColor=shadow)
        .background(surface).padding(horizontal=15.dp).padding(top=5.dp,bottom=12.dp)) {
        Row(Modifier.fillMaxWidth().padding(start=3.dp), verticalAlignment=Alignment.CenterVertically) {
            Txt(s.assistantName.uppercase() + " 在问",11,rose,Modifier.weight(1f).padding(top=8.dp),strong=true,lines=1,family=bodyFace)
            Box(Modifier.size(40.dp,36.dp).clip(CircleShape)
                .clickable(enabled=ready, role=Role.Button, onClick=s::dismissAsk),Alignment.Center) {
                Icon(Lucide.X,"跳过这个问题",Modifier.size(17.dp),tint=Muted)
            }
        }
        Column(Modifier.weight(1f,fill=false).verticalScroll(rememberScrollState())) {
            Txt(card.str("question"),17,Ink,Modifier.padding(start=3.dp,end=6.dp,bottom=11.dp),
                strong=true,family=bodyFace)
            card.strings("options").forEachIndexed { index, option ->
                Box(Modifier.fillMaxWidth().height(1.dp).background(stroke))
                Row(Modifier.fillMaxWidth().heightIn(min=50.dp).clickable(
                    enabled=ready,role=Role.Button,onClickLabel=card.choiceText(index)
                ) { s.respond(card,index) }.padding(horizontal=3.dp,vertical=10.dp),
                    verticalAlignment=Alignment.CenterVertically) {
                    Box(Modifier.size(28.dp).background(rose.copy(alpha=.1f),CircleShape),Alignment.Center) {
                        Txt(('A'+index).toString(),12,rose,strong=true,family=bodyFace)
                    }
                    Txt(option,15,Ink,Modifier.weight(1f).padding(horizontal=12.dp),family=bodyFace)
                    Icon(Lucide.ChevronRight,null,Modifier.size(16.dp),tint=Muted.copy(alpha=.68f))
                }
            }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(stroke))
        val inputShape = RoundedCornerShape(25.dp)
        Row(Modifier.padding(top=12.dp).fillMaxWidth().shadow(5.dp,inputShape,ambientColor=shadow,spotColor=shadow)
            .background(surface).border(1.dp,stroke,inputShape).padding(start=16.dp,end=4.dp),
            verticalAlignment=Alignment.CenterVertically) {
            BasicTextField(draft,change,Modifier.weight(1f).heightIn(min=50.dp)
                .semantics { contentDescription="自己填写答案" },
                enabled=ready,maxLines=3,cursorBrush=SolidColor(rose),
                textStyle=TextStyle(fontFamily=bodyFace,color=Ink,fontSize=15.sp,lineHeight=22.sp),
                decorationBox={ text ->
                    Box(Modifier.padding(vertical=10.dp),contentAlignment=Alignment.CenterStart) {
                        if (draft.isEmpty()) Txt("自己写一个答案…",15,Muted.copy(alpha=.75f),family=bodyFace)
                        text()
                    }
                })
            Box(Modifier.size(42.dp).clip(CircleShape).clickable(enabled=send,role=Role.Button) {
                s.respond(card,custom=draft)
            },Alignment.Center) {
                Box(Modifier.size(35.dp).background(if (send) rose else rose.copy(alpha=.08f),CircleShape),
                    Alignment.Center) {
                    Icon(Lucide.Send,"发送回答",Modifier.size(17.dp),
                        tint=if (send) surface else rose.copy(alpha=.36f))
                }
            }
        }
    }
}
