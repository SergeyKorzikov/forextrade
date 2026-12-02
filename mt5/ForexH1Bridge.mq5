// ForexH1 1.00: H1 data and broker execution bridge, one instance per symbol.
#property strict
#property version "1.00"
#include <Trade/Trade.mqh>

input string ControllerURL="http://127.0.0.1:8765";
input string ConnectionToken="";
input bool AllowTrading=false;
input bool AllowRealAccount=false;
input ulong MagicNumber=206120201;
input int PollSeconds=5;
input int SlippagePoints=20;
input double RoundTurnCommissionPerLot=0.0;

CTrade trade;
string acknowledgements[];
string namespace_key,lock_key;
bool owns_lock=false;
datetime history_from=0;
string display_status="Waiting for the local application";

string Num(double value,int digits=12) { return DoubleToString(value,digits); }
string Flag(bool value) { return value ? "true" : "false"; }
uint Hash(string value) {
   uint h=2166136261;
   for(int i=0;i<StringLen(value);i++) { h^=(uint)StringGetCharacter(value,i);h*=16777619; }
   return h;
}
string Key(string suffix) { return namespace_key+suffix; }
string Escape(string value) {
   StringReplace(value,"\\","\\\\");StringReplace(value,"\"","\\\"");
   StringReplace(value,"\r"," ");StringReplace(value,"\n"," ");StringReplace(value,"\t"," ");
   return value;
}
void Ack(string id,string state,string message,long position_id=0,double volume=0,double fill=0,double risk=0,bool halt=false) {
   int n=ArraySize(acknowledgements);
   if(n>=50) return;
   ArrayResize(acknowledgements,n+1);
   acknowledgements[n]="{\"id\":\""+Escape(id)+"\",\"state\":\""+state+"\",\"message\":\""+Escape(message)+
      "\",\"position_id\":\""+IntegerToString(position_id)+"\",\"volume\":"+Num(volume)+
      ",\"fill\":"+Num(fill)+",\"risk\":"+Num(risk,2)+",\"halt\":"+Flag(halt)+"}";
}
double Loss(string symbol,int side,double volume,double opening,double stop) {
   double profit=0;
   if(!OrderCalcProfit(side>0?ORDER_TYPE_BUY:ORDER_TYPE_SELL,symbol,volume,opening,stop,profit)) return -1;
   return MathMax(0,-profit);
}
double Tick(string symbol) {
   double tick=SymbolInfoDouble(symbol,SYMBOL_TRADE_TICK_SIZE);
   return tick>0?tick:SymbolInfoDouble(symbol,SYMBOL_POINT);
}
double Price(string symbol,double value,bool upward) {
   double tick=Tick(symbol);
   if(tick<=0) return 0;
   double scaled=value/tick;
   return NormalizeDouble((upward?MathCeil(scaled-1e-9):MathFloor(scaled+1e-9))*tick,
                          (int)SymbolInfoInteger(symbol,SYMBOL_DIGITS));
}
double Lots(double value) {
   double step=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
   if(step<=0) return 0;
   return NormalizeDouble(MathFloor(value/step+1e-9)*step,8);
}
ulong FindPosition(string id) {
   for(int i=PositionsTotal()-1;i>=0;i--) {
      ulong ticket=PositionGetTicket(i);
      if(ticket && PositionGetInteger(POSITION_MAGIC)==(long)MagicNumber &&
         PositionGetString(POSITION_SYMBOL)==_Symbol &&
         PositionGetString(POSITION_COMMENT)=="FXH1:"+id) return ticket;
   }
   return 0;
}
bool HasSymbolPosition() {
   for(int i=PositionsTotal()-1;i>=0;i--) {
      if(PositionGetTicket(i) && PositionGetString(POSITION_SYMBOL)==_Symbol) return true;
   }
   return false;
}
bool CloseVerified(ulong ticket) {
   if(!PositionSelectByTicket(ticket)) return true;
   bool sent=trade.PositionClose(ticket);
   return sent && trade.ResultRetcode()==TRADE_RETCODE_DONE && !PositionSelectByTicket(ticket);
}
void ReportPosition(string id,ulong ticket) {
   if(!PositionSelectByTicket(ticket)) { Ack(id,"UNKNOWN","Position disappeared during reconciliation");return; }
   long pid=PositionGetInteger(POSITION_IDENTIFIER);
   int side=PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY?1:-1;
   double opening=PositionGetDouble(POSITION_PRICE_OPEN);
   double stop=PositionGetDouble(POSITION_SL);
   double volume=PositionGetDouble(POSITION_VOLUME);
   double budget=GlobalVariableCheck(Key(id+"_r"))?GlobalVariableGet(Key(id+"_r")):0;
   if(stop<=0 || side*(opening-stop)<=0) {
      bool closed=CloseVerified(ticket);
      Ack(id,closed?"CLOSED":"OPEN","Stop loss unconfirmed. Protective close attempted.",pid,volume,opening,0,true);
      return;
   }
   double risk=Loss(_Symbol,side,volume,opening,stop);
   if(risk<0) {
      Ack(id,"OPEN","Unable to verify monetary risk",pid,volume,opening,0,true);return;
   }
   risk+=RoundTurnCommissionPerLot*volume;
   if(budget<=0 || risk>budget+0.01) {
      bool closed=CloseVerified(ticket);
      Ack(id,closed?"CLOSED":"OPEN","Filled risk exceeded budget. Protective close attempted.",pid,volume,opening,risk,true);
      return;
   }
   double target=Price(_Symbol,opening+side*2*side*(opening-stop),side>0);
   // Absolute ticket, never POSITION_IDENTIFIER, is passed to PositionModify.
   if(MathAbs(PositionGetDouble(POSITION_TP)-target)>Tick(_Symbol)*0.51) {
      bool changed=trade.PositionModify(ticket,stop,target);
      uint rc=trade.ResultRetcode();
      if(!changed || (rc!=TRADE_RETCODE_DONE && rc!=TRADE_RETCODE_NO_CHANGES) ||
         !PositionSelectByTicket(ticket) || MathAbs(PositionGetDouble(POSITION_TP)-target)>Tick(_Symbol)*0.51) {
         Ack(id,"OPEN","2R take profit unconfirmed: "+trade.ResultRetcodeDescription(),pid,volume,opening,risk,true);return;
      }
   }
   GlobalVariableSet(Key(id),2);GlobalVariablesFlush();
   Ack(id,"OPEN","Fill and SL/TP confirmed",pid,volume,opening,risk);
}
bool Resolve(string id,bool reconcile_only=false) {
   ulong ticket=FindPosition(id);
   if(ticket) { ReportPosition(id,ticket);return true; }
   // Check the complete history for this exact command, including positions already closed.
   if(!HistorySelect(0,TimeCurrent())) { Ack(id,"UNKNOWN","Trade history is unavailable");return true; }
   long pid=0;
   for(int i=HistoryDealsTotal()-1;i>=0;i--) {
      ulong deal=HistoryDealGetTicket(i);
      if(HistoryDealGetInteger(deal,DEAL_MAGIC)==(long)MagicNumber &&
         HistoryDealGetString(deal,DEAL_SYMBOL)==_Symbol &&
         HistoryDealGetString(deal,DEAL_COMMENT)=="FXH1:"+id) {
         pid=HistoryDealGetInteger(deal,DEAL_POSITION_ID);break;
      }
   }
   if(pid) {
      // A position can have a changed ticket; recover by stable identifier.
      for(int i=PositionsTotal()-1;i>=0;i--) {
         ulong current=PositionGetTicket(i);
         if(current && PositionGetInteger(POSITION_IDENTIFIER)==pid &&
            PositionGetInteger(POSITION_MAGIC)==(long)MagicNumber) {
            ReportPosition(id,current);return true;
         }
      }
      Ack(id,"CLOSED","The executed position is already closed",pid);return true;
   }
   bool active_order=false;
   for(int i=OrdersTotal()-1;i>=0;i--) {
      ulong order=OrderGetTicket(i);
      if(order && OrderGetInteger(ORDER_MAGIC)==(long)MagicNumber &&
         OrderGetString(ORDER_COMMENT)=="FXH1:"+id) active_order=true;
   }
   if(active_order) { Ack(id,"UNKNOWN","Order is awaiting execution");return true; }
   if(GlobalVariableCheck(Key(id))) {
      double mark=GlobalVariableGet(Key(id));
      Ack(id,mark<0?"REJECTED":"UNKNOWN",mark<0?"Command was previously rejected":"Execution status is unresolved");
      return true;
   }
   if(reconcile_only) { Ack(id,"REJECTED","No order sent. New entries are disabled.");return true; }
   return false;
}
bool ExecutionLock() {
   string key=Key("execution_lock");
   GlobalVariableTemp(key);
   return GlobalVariableSetOnCondition(key,1,0);
}
void ExecutionUnlock() { GlobalVariableSet(Key("execution_lock"),0); }
void Reject(string id,string message,bool own_attempt=false) {
   if(!own_attempt) {
      if(!ExecutionLock()) { Ack(id,"UNKNOWN","Execution ledger is busy");return; }
      if(GlobalVariableCheck(Key(id)) && GlobalVariableGet(Key(id))>0) {
         ExecutionUnlock();Resolve(id);return;
      }
   }
   GlobalVariableSet(Key(id),-1);GlobalVariablesFlush();
   if(!own_attempt) ExecutionUnlock();
   Ack(id,"REJECTED",message);
}
void OpenCommand(string &f[]) {
   if(ArraySize(f)!=10) return;
   string id=f[1];
   if(StringLen(id)!=20) return;
   if(Resolve(id)) return;
   int side=(int)StringToInteger(f[2]);
   double budget=StringToDouble(f[3]),distance=StringToDouble(f[4]),reference=StringToDouble(f[5]),atr=StringToDouble(f[6]);
   datetime expires=(datetime)StringToInteger(f[7]);
   double min_stop=StringToDouble(f[8]),max_spread=StringToDouble(f[9]);
   if((side!=1 && side!=-1) || budget<=0 || distance<=0 || atr<=0 || reference<=0 ||
      !MathIsValidNumber(budget) || !MathIsValidNumber(distance) || MathAbs(distance-1.5*atr)>Tick(_Symbol)) {
      Reject(id,"Command parameters failed validation");return;
   }
   if(!AllowTrading || !MQLInfoInteger(MQL_TRADE_ALLOWED) || !TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ||
      !AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) || !AccountInfoInteger(ACCOUNT_TRADE_EXPERT)) {
      Reject(id,"Algo trading is disabled");return;
   }
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE)==ACCOUNT_TRADE_MODE_REAL && !AllowRealAccount) {
      Reject(id,"Live account is not allowed");return;
   }
   if(TimeTradeServer()>expires || expires-TimeTradeServer()>900) { Reject(id,"Command expired");return; }
   if(budget>AccountInfoDouble(ACCOUNT_EQUITY)*.03+0.01) { Reject(id,"Risk exceeds 3% of current equity");return; }
   if(HasSymbolPosition()) { Reject(id,"A position already exists for this instrument");return; }
   MqlTick quote;
   if(!SymbolInfoTick(_Symbol,quote) || quote.bid<=0 || quote.ask<quote.bid || TimeTradeServer()-quote.time>5) {
      Reject(id,"No fresh quote");return;
   }
   double opening=side>0?quote.ask:quote.bid;
   if((quote.ask-quote.bid)/((quote.ask+quote.bid)/2)>max_spread ||
      MathAbs(opening-reference)>.25*atr) { Reject(id,"Spread or entry price exceeded its limit");return; }
   double stop=Price(_Symbol,opening-side*distance,side<0?false:true);
   double risk_distance=side*(opening-stop);
   double target=Price(_Symbol,opening+side*2*risk_distance,side>0);
   double minimum=SymbolInfoInteger(_Symbol,SYMBOL_TRADE_STOPS_LEVEL)*SymbolInfoDouble(_Symbol,SYMBOL_POINT);
   if(risk_distance<=0 || risk_distance/opening<min_stop ||
      (side>0 && (quote.bid-stop<minimum || target-quote.bid<minimum)) ||
      (side<0 && (stop-quote.ask<minimum || quote.ask-target<minimum))) {
      Reject(id,"Broker stop or target distance is invalid");return;
   }
   double vmax=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX),vmin=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   double probe=MathMin(1.0,vmax);
   if(probe<=0 || vmin<=0) { Reject(id,"Volume specification is unavailable");return; }
   double loss=Loss(_Symbol,side,probe,opening,stop);
   if(loss<=0) { Reject(id,"Unable to calculate loss at the stop");return; }
   double loss_per_lot=loss/probe+RoundTurnCommissionPerLot;
   // 5% reserve inside the requested budget for slippage/rounding; never round up to min lot.
   double volume=Lots(MathMin(vmax,.95*budget/loss_per_lot));
   double free=AccountInfoDouble(ACCOUNT_MARGIN_FREE)*.95,margin=0;
   for(int tries=0;tries<10;tries++) {
      if(volume<vmin) { Reject(id,"Minimum lot exceeds risk budget");return; }
      if(!OrderCalcMargin(side>0?ORDER_TYPE_BUY:ORDER_TYPE_SELL,_Symbol,volume,opening,margin)) {
         Reject(id,"Unable to calculate margin");return;
      }
      if(margin<=free) break;
      volume=Lots(MathMin(volume-SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP),volume*free*.95/margin));
   }
   if(volume<vmin || margin>free || margin<=0) { Reject(id,"Insufficient free margin");return; }
   // Persist intent BEFORE the broker call. A lost HTTP response cannot cause a second order.
   if(!ExecutionLock()) { Ack(id,"UNKNOWN","Execution ledger is busy");return; }
   if(GlobalVariableCheck(Key(id))) { ExecutionUnlock();Resolve(id);return; }
   GlobalVariableSet(Key(id+"_r"),budget);
   GlobalVariableSet(Key(id),1);GlobalVariablesFlush();
   ExecutionUnlock();
   trade.SetExpertMagicNumber(MagicNumber);
   trade.SetDeviationInPoints(SlippagePoints);
   trade.SetTypeFillingBySymbol(_Symbol);
   trade.SetAsyncMode(false);
   bool sent=side>0?trade.Buy(volume,_Symbol,0,stop,target,"FXH1:"+id):trade.Sell(volume,_Symbol,0,stop,target,"FXH1:"+id);
   uint rc=trade.ResultRetcode();
   ulong ticket=FindPosition(id);
   if(ticket) { ReportPosition(id,ticket);return; }
   if(rc==TRADE_RETCODE_DONE || rc==TRADE_RETCODE_DONE_PARTIAL || rc==TRADE_RETCODE_PLACED ||
      rc==TRADE_RETCODE_TIMEOUT || rc==TRADE_RETCODE_CONNECTION) {
      Resolve(id);return;
   }
   Reject(id,"Broker rejected the order: "+IntegerToString(rc)+" "+trade.ResultRetcodeDescription()+(sent?"":""),true);
}
string PositionsJSON() {
   string result="[";
   bool comma=false;
   for(int i=0;i<PositionsTotal();i++) {
      ulong ticket=PositionGetTicket(i);if(!ticket) continue;
      string symbol=PositionGetString(POSITION_SYMBOL),comment=PositionGetString(POSITION_COMMENT);
      int side=PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY?1:-1;
      double sl=PositionGetDouble(POSITION_SL),volume=PositionGetDouble(POSITION_VOLUME);
      double remaining=sl>0?Loss(symbol,side,volume,PositionGetDouble(POSITION_PRICE_CURRENT),sl):0;
      bool has_stop=sl>0 && remaining>=0;
      bool mine=PositionGetInteger(POSITION_MAGIC)==(long)MagicNumber && StringFind(comment,"FXH1:")==0;
      if(comma)result+=",";comma=true;
      result+="{\"position_id\":\""+IntegerToString(PositionGetInteger(POSITION_IDENTIFIER))+"\",\"ticket\":\""+
         IntegerToString((long)ticket)+"\",\"symbol\":\""+Escape(symbol)+"\",\"risk\":"+Num(MathMax(0,remaining),2)+
         ",\"has_stop\":"+Flag(has_stop)+",\"mine\":"+Flag(mine)+",\"command\":\""+
         Escape(mine?StringSubstr(comment,5):"")+"\",\"volume\":"+Num(volume)+"}";
   }
   return result+"]";
}
string DealsJSON(datetime until) {
   string result="[";bool comma=false;
   if(!HistorySelect(history_from-60,until)) return "";
   for(int i=0;i<HistoryDealsTotal();i++) {
      ulong deal=HistoryDealGetTicket(i);
      if(HistoryDealGetString(deal,DEAL_SYMBOL)!=_Symbol) continue;
      int entry=(int)HistoryDealGetInteger(deal,DEAL_ENTRY);
      if(entry!=DEAL_ENTRY_IN && entry!=DEAL_ENTRY_OUT && entry!=DEAL_ENTRY_OUT_BY) continue;
      bool mine=HistoryDealGetInteger(deal,DEAL_MAGIC)==(long)MagicNumber;
      double net=HistoryDealGetDouble(deal,DEAL_PROFIT)+HistoryDealGetDouble(deal,DEAL_COMMISSION)+
                 HistoryDealGetDouble(deal,DEAL_SWAP)+HistoryDealGetDouble(deal,DEAL_FEE);
      if(comma)result+=",";comma=true;
      result+="{\"ticket\":\""+IntegerToString((long)deal)+"\",\"position_id\":\""+
         IntegerToString(HistoryDealGetInteger(deal,DEAL_POSITION_ID))+"\",\"symbol\":\""+Escape(_Symbol)+
         "\",\"time\":"+IntegerToString(HistoryDealGetInteger(deal,DEAL_TIME))+",\"entry\":"+IntegerToString(entry)+
         ",\"reason\":"+IntegerToString(HistoryDealGetInteger(deal,DEAL_REASON))+",\"mine\":"+Flag(mine)+",\"net\":"+Num(net,2)+"}";
   }
   return result+"]";
}
string Snapshot(datetime until) {
   MqlTick quote;if(!SymbolInfoTick(_Symbol,quote)) return "";
   MqlRates rates[];ArraySetAsSeries(rates,false);
   int count=CopyRates(_Symbol,PERIOD_H1,1,500,rates);
   if(count<500) { display_status="Loading 500 H1 bars from MT5";return ""; }
   string bars="[";
   for(int i=0;i<count;i++) {
      if(i)bars+=",";
      bars+="["+IntegerToString((long)rates[i].time)+","+Num(rates[i].open)+","+Num(rates[i].high)+","+
            Num(rates[i].low)+","+Num(rates[i].close)+"]";
   }
   bars+="]";
   string acks="[";
   for(int i=0;i<ArraySize(acknowledgements);i++) { if(i)acks+=",";acks+=acknowledgements[i]; }
   acks+="]";
   MqlDateTime date;TimeToStruct(until,date);
   string day=IntegerToString(date.year)+"-"+IntegerToString(date.mon)+"-"+IntegerToString(date.day);
   bool terminal=TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) && MQLInfoInteger(MQL_TRADE_ALLOWED) &&
                 AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) && AccountInfoInteger(ACCOUNT_TRADE_EXPERT);
   string deals=DealsJSON(until);
   if(deals=="") { display_status="Account history is still loading";return ""; }
   string result="{\"version\":1,\"symbol\":\""+Escape(_Symbol)+"\",\"server_time\":"+IntegerToString((long)until)+
      ",\"day_key\":\""+day+"\",\"ea_trade_enabled\":"+Flag(AllowTrading)+",\"terminal_trade_enabled\":"+Flag(terminal)+
      ",\"ea_real_allowed\":"+Flag(AllowRealAccount)+",\"pending_orders\":"+IntegerToString(OrdersTotal())+
      ",\"account\":{\"login\":\""+IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN))+"\",\"server\":\""+
      Escape(AccountInfoString(ACCOUNT_SERVER))+"\",\"currency\":\""+Escape(AccountInfoString(ACCOUNT_CURRENCY))+
      "\",\"demo\":"+Flag(AccountInfoInteger(ACCOUNT_TRADE_MODE)==ACCOUNT_TRADE_MODE_DEMO)+
      ",\"equity\":"+Num(AccountInfoDouble(ACCOUNT_EQUITY),2)+",\"balance\":"+Num(AccountInfoDouble(ACCOUNT_BALANCE),2)+"}"+
      ",\"quote\":{\"bid\":"+Num(quote.bid)+",\"ask\":"+Num(quote.ask)+",\"age\":"+IntegerToString((long)MathMax(0,until-quote.time))+
      "},\"positions\":"+PositionsJSON()+",\"deals\":"+deals+",\"bars\":"+bars+",\"acks\":"+acks+"}";
   return result;
}
int OnInit() {
   if(StringLen(ConnectionToken)<32 || PollSeconds<2 || PollSeconds>60 || RoundTurnCommissionPerLot<0) {
      Print("Set ConnectionToken from the dashboard, PollSeconds to 2–60, and commission to zero or higher.");return INIT_PARAMETERS_INCORRECT;
   }
   string prefix="http://127.0.0.1:";
   string port_text=StringSubstr(ControllerURL,StringLen(prefix));
   int port=(int)StringToInteger(port_text);
   if(StringFind(ControllerURL,prefix)!=0 || port<1024 || port>65535 || IntegerToString(port)!=port_text) {
      Print("Use an address such as http://127.0.0.1:8765 without a path or trailing slash.");return INIT_PARAMETERS_INCORRECT;
   }
   namespace_key="FH1_"+IntegerToString((long)Hash(AccountInfoString(ACCOUNT_SERVER)+"|"+
                    IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN))+"|"+IntegerToString((long)MagicNumber)))+"_";
   lock_key=Key("lock_"+IntegerToString((long)Hash(_Symbol)));
   GlobalVariableTemp(lock_key);
   double old=GlobalVariableGet(lock_key),now=(double)TimeLocal();
   if((old>0 && now-old<180) || !GlobalVariableSetOnCondition(lock_key,now,old)) {
      Print("An Expert Advisor instance is already running on ",_Symbol);return INIT_FAILED;
   }
   owns_lock=true;
   string hkey=Key("hist_"+IntegerToString((long)Hash(_Symbol)));
   history_from=GlobalVariableCheck(hkey)?(datetime)GlobalVariableGet(hkey):TimeCurrent()-30*86400;
   trade.SetExpertMagicNumber(MagicNumber);trade.SetAsyncMode(false);
   EventSetTimer(PollSeconds);
   return INIT_SUCCEEDED;
}
void OnDeinit(const int reason) {
   EventKillTimer();if(owns_lock)GlobalVariableDel(lock_key);Comment("");
}
void OnTimer() {
   if(!owns_lock)return;
   GlobalVariableSet(lock_key,(double)TimeLocal());
   datetime until=TimeTradeServer();
   if(until<=0 || !TerminalInfoInteger(TERMINAL_CONNECTED)) { Comment("ForexH1: terminal disconnected");return; }
   if(history_from<=0 || history_from>until) history_from=until-30*86400;
   string payload=Snapshot(until);
   if(payload=="") { Comment("ForexH1\n",display_status);return; }
   char request[],response[];
   int n=StringToCharArray(payload,request,0,WHOLE_ARRAY,CP_UTF8);
   if(n>0)ArrayResize(request,n-1);
   string headers="Content-Type: application/json\r\nAuthorization: Bearer "+ConnectionToken+"\r\n";
   string response_headers;
   ResetLastError();
   int code=WebRequest("POST",ControllerURL+"/v1/poll",headers,2000,request,response,response_headers);
   if(code!=200) {
      display_status="Application unreachable: HTTP "+IntegerToString(code)+", error "+IntegerToString(GetLastError());
      Comment("ForexH1\n",display_status,"\nActive SL/TP orders remain with the broker.");return;
   }
   ArrayResize(acknowledgements,0);
   history_from=until;
   GlobalVariableSet(Key("hist_"+IntegerToString((long)Hash(_Symbol))),(double)history_from);
   string answer=CharArrayToString(response,0,WHOLE_ARRAY,CP_UTF8);
   StringReplace(answer,"\r","");StringReplace(answer,"\n","");
   string fields[];int count=StringSplit(answer,'|',fields);
   if(count>=1 && fields[0]=="OPEN") { OpenCommand(fields);display_status="Command checked with the broker"; }
   else if(count==2 && fields[0]=="RECONCILE") { Resolve(fields[1],true);display_status="Reconciling command"; }
   else display_status=answer;
   Comment("ForexH1 · ",_Symbol,"\n",display_status,"\nEA trading: ",AllowTrading?"enabled":"disabled",
           " · Live account: ",AllowRealAccount?"allowed":"blocked");
}
