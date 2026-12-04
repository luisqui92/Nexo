package bo.ia.chatgo.nexo.agent;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.MediaRecorder;
import android.os.Bundle;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.widget.*;
import org.json.*;
import java.io.*;
import java.net.*;
import javax.net.ssl.HttpsURLConnection;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.concurrent.*;

public final class MainActivity extends Activity {
    private static final String BASE="https://app.chatgo.ia.bo";
    private static final int INK=0xff203732, GREEN=0xff164d45, PAPER=0xfff5f4ef,
        WHITE=0xffffffff, MUTED=0xff52645e, LINE=0xffdce1d9, CLAY=0xffa14e35;
    private final ExecutorService io=Executors.newSingleThreadExecutor();
    private final Handler ui=new Handler(Looper.getMainLooper());
    private volatile String cookie="";
    private JSONObject profile=new JSONObject(), state=new JSONObject();
    private LinearLayout root, content, nav;
    private TextView status;
    private Button loginButton;
    private String page="Hoy";
    private boolean busy=false, logged=false, destroyed=false;
    private MediaRecorder recorder;
    private File recording;
    private String recordingVisit="";
    private boolean foreground=false;
    private JSONObject visit;
    private JSONObject sheet;
    private EditText transcript;
    private CheckBox consent;
    private static final int MIC=21, PICK_ATTACHMENT=41;
    private String attachmentKind="",attachmentParent="",attachmentOwner="",attachmentKey="";
    private android.net.Uri attachmentUri;
    private String attachmentName="",attachmentMime="";
    private AttachmentPreview preview;

    interface Work { JSONObject run() throws Exception; }
    interface Result { void accept(JSONObject value) throws Exception; }

    @Override public void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().setStatusBarColor(GREEN);
        getWindow().setNavigationBarColor(PAPER);
        AttachmentPreview.cleanAbandoned(getCacheDir());
        login();
    }
    private int dp(float n){return (int)(getResources().getDisplayMetrics().density*n+.5f);}
    private GradientDrawable bg(int fill,int stroke,int radius){
        GradientDrawable d=new GradientDrawable();d.setColor(fill);d.setCornerRadius(dp(radius));
        if(stroke!=0)d.setStroke(dp(1),stroke);return d;
    }
    private TextView text(String value,int size,int color,boolean bold){
        TextView t=new TextView(this);t.setText(value);t.setTextSize(size);t.setTextColor(color);
        t.setLineSpacing(dp(3),1);if(bold)t.setTypeface(Typeface.DEFAULT,Typeface.BOLD);return t;
    }
    private LinearLayout column(){LinearLayout l=new LinearLayout(this);l.setOrientation(LinearLayout.VERTICAL);return l;}
    private LinearLayout horizontal(){LinearLayout l=new LinearLayout(this);l.setOrientation(LinearLayout.HORIZONTAL);l.setGravity(Gravity.CENTER_VERTICAL);return l;}
    private void space(LinearLayout l,int n){l.addView(new View(this),new LinearLayout.LayoutParams(1,dp(n)));}
    private void rule(LinearLayout l){View v=new View(this);v.setBackgroundColor(LINE);l.addView(v,new LinearLayout.LayoutParams(-1,dp(1)));}
    private Button button(String label,boolean primary,Runnable task){
        Button b=new Button(this);b.setText(label);b.setAllCaps(false);b.setTextSize(15);b.setMinHeight(dp(48));
        b.setTextColor(primary?WHITE:GREEN);b.setBackground(bg(primary?GREEN:WHITE,primary?0:LINE,8));
        b.setPadding(dp(12),dp(8),dp(12),dp(8));
        b.setOnClickListener(v->{if(!busy)task.run();else notice("Operación en curso.");});return b;
    }
    private void action(LinearLayout l,String label,boolean primary,Runnable task){
        l.addView(button(label,primary,task),new LinearLayout.LayoutParams(-1,dp(52)));space(l,10);
    }
    private EditText field(LinearLayout l,String label,String value,boolean secret,boolean multiline){
        l.addView(text(label,13,MUTED,true));space(l,6);
        EditText e=new EditText(this);e.setTextSize(16);e.setTextColor(INK);e.setText(value);
        e.setPadding(dp(12),dp(10),dp(12),dp(10));e.setBackground(bg(WHITE,LINE,7));
        e.setInputType(InputType.TYPE_CLASS_TEXT | (secret?InputType.TYPE_TEXT_VARIATION_PASSWORD:
            multiline?InputType.TYPE_TEXT_FLAG_MULTI_LINE:InputType.TYPE_TEXT_FLAG_CAP_SENTENCES));
        if(multiline){e.setMinLines(4);e.setGravity(Gravity.TOP);}else e.setSingleLine(true);
        if(secret){e.setTransformationMethod(android.text.method.PasswordTransformationMethod.getInstance());e.setTypeface(Typeface.DEFAULT);e.setSaveEnabled(false);}
        l.addView(e,new LinearLayout.LayoutParams(-1,-2));space(l,14);return e;
    }
    private void frame(boolean signed,String title,String subtitle){
        loginButton=null;
        root=column();root.setBackgroundColor(PAPER);
        root.setOnApplyWindowInsetsListener((v,insets)->{
            if(Build.VERSION.SDK_INT>=30){
                android.graphics.Insets i=insets.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                v.setPadding(i.left,i.top,i.right,i.bottom);
            }else v.setPadding(insets.getSystemWindowInsetLeft(),insets.getSystemWindowInsetTop(),insets.getSystemWindowInsetRight(),insets.getSystemWindowInsetBottom());
            return insets;
        });
        LinearLayout mast=horizontal();mast.setBackgroundColor(GREEN);mast.setPadding(dp(20),dp(12),dp(20),dp(12));
        TextView brand=text("nexo.",27,WHITE,true);mast.addView(brand,new LinearLayout.LayoutParams(0,-2,1));
        mast.addView(text("AGENTE",11,0xffb8d5c9,true));root.addView(mast,new LinearLayout.LayoutParams(-1,dp(66)));
        ScrollView scroll=new ScrollView(this);scroll.setFillViewport(true);
        content=column();content.setPadding(dp(20),dp(24),dp(20),dp(24));scroll.addView(content);
        root.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
        content.addView(text(title,29,INK,true));space(content,7);content.addView(text(subtitle,14,MUTED,false));space(content,22);
        status=text("",14,CLAY,false);status.setVisibility(View.GONE);content.addView(status);
        if(signed){
            nav=horizontal();nav.setBackgroundColor(WHITE);rule(root);
            for(String n:new String[]{"Hoy","Clientes","Inmuebles","Visitas","Cuenta"}){
                TextView item=text(n,12,n.equals(page)?GREEN:MUTED,n.equals(page));item.setGravity(Gravity.CENTER);
                item.setOnClickListener(v->{if(busy||recorder!=null){notice("Terminá la operación actual.");return;}show(n);});
                nav.addView(item,new LinearLayout.LayoutParams(0,dp(60),1));
            }
            root.addView(nav);
        }
        setContentView(root);root.requestApplyInsets();
    }
    private void notice(String s){if(status!=null){status.setText(s);status.setVisibility(View.VISIBLE);}Toast.makeText(this,s,Toast.LENGTH_SHORT).show();}
    private void loginBusy(boolean value){
        if(loginButton!=null){loginButton.setEnabled(!value);loginButton.setText(value?"Conectando…":"Iniciar sesión");}
    }
    private void job(String label,Work work,Result result){
        if(busy)return;busy=true;loginBusy(true);notice(label);
        io.execute(()->{try{JSONObject data=work.run();ui.post(()->{
            if(destroyed)return;busy=false;loginBusy(false);try{result.accept(data);}catch(Exception e){notice("No se pudo presentar la respuesta.");}
        });}catch(Exception e){ui.post(()->{if(destroyed)return;busy=false;loginBusy(false);
            notice(e instanceof ApiError?e.getMessage():!logged?"No se pudo conectar con Nexo. Verificá internet y que el servidor esté disponible.":"No se pudo conectar. Revisá tu conexión e intentá nuevamente.");
        });}});
    }
    static final class ApiError extends IOException {ApiError(String s){super(s);}}
    private JSONObject request(String method,String path,JSONObject data)throws Exception{
        return requestBytes(method,path,data==null?null:data.toString().getBytes(StandardCharsets.UTF_8),"application/json");
    }
    private JSONObject requestBytes(String method,String path,byte[] data,String mime)throws Exception{
        return requestBytes(method,path,data,mime,null);
    }
    private JSONObject requestBytes(String method,String path,byte[] data,String mime,String uploadKey)throws Exception{
        if(!path.startsWith("/api/"))throw new IOException("Invalid API path");
        HttpsURLConnection c=(HttpsURLConnection)new URL(BASE+path).openConnection();
        c.setInstanceFollowRedirects(false);c.setConnectTimeout(10000);c.setReadTimeout(path.equals("/api/auth/agent-login")||!logged?15000:90000);
        c.setRequestMethod(method);c.setRequestProperty("Accept","application/json");
        c.setRequestProperty("Origin",BASE);if(uploadKey!=null)c.setRequestProperty("Idempotency-Key",uploadKey);if(!cookie.isEmpty())c.setRequestProperty("Cookie",cookie);
        try{
            if(data!=null){c.setDoOutput(true);c.setRequestProperty("Content-Type",mime);c.setFixedLengthStreamingMode(data.length);
                try(OutputStream o=c.getOutputStream()){o.write(data);}}
            int code=c.getResponseCode();
            InputStream raw=code>=400?c.getErrorStream():c.getInputStream();ByteArrayOutputStream out=new ByteArrayOutputStream();
            if(raw!=null)try(InputStream in=raw){byte[] buf=new byte[8192];int n;while((n=in.read(buf))!=-1){
                if(out.size()+n>8*1024*1024)throw new IOException("Response limit");out.write(buf,0,n);}}
            String body=out.toString("UTF-8");JSONObject response;
            try{response=new JSONObject(body);}catch(JSONException e){throw new ApiError("El servidor Nexo no devolvió una respuesta válida (HTTP "+code+").");}
            if(code<200||code>=300)throw new ApiError(response.optString("error","Solicitud no disponible."));
            for(Map.Entry<String,List<String>> h:c.getHeaderFields().entrySet()){
                if("Set-Cookie".equalsIgnoreCase(h.getKey()))for(String val:h.getValue())
                    if(val.startsWith("nexo_session="))cookie=val.split(";",2)[0];
            }
            return response;
        }finally{c.disconnect();}
    }
    private static JSONObject obj(Object... args)throws JSONException{
        JSONObject j=new JSONObject();for(int i=0;i<args.length;i+=2)j.put((String)args[i],args[i+1]);return j;
    }
    private static String enc(String v)throws Exception{return URLEncoder.encode(v,"UTF-8").replace("+","%20");}
    private JSONArray rows(String key){JSONArray a=state.optJSONArray(key);return a==null?new JSONArray():a;}
    private JSONObject find(String key,String id){for(int i=0;i<rows(key).length();i++){JSONObject r=rows(key).optJSONObject(i);if(r!=null&&id.equals(r.optString("id")))return r;}return new JSONObject();}
    private String name(String key,String id,String field){return find(key,id).optString(field,"Sin asignar");}
    private void login(){
        logged=false;frame(false,"Tu jornada empieza aquí","Acceso exclusivo para asesores inmobiliarios.");
        EditText user=field(content,"Usuario","",false,false);user.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        EditText pass=field(content,"Contraseña","",true,false);
        loginButton=button("Iniciar sesión",true,()->{
            String u=user.getText().toString().trim(),p=pass.getText().toString();
            if(u.isEmpty()||p.isEmpty()){notice("Ingresá usuario y contraseña.");return;}
            pass.setText("");
            job("Conectando…",()->{cookie="";JSONObject auth=request("POST","/api/auth/agent-login",obj("username",u,"password",p));
                JSONObject identity=auth.getJSONObject("user");
                if(!"advisor".equals(identity.optString("role"))||!"agency".equals(identity.optString("workspaceKind"))){
                    try{request("POST","/api/auth/logout",obj());}finally{cookie="";}
                    throw new ApiError("Esta aplicación es para agentes. Gerencia utiliza la web.");
                }
                return obj("profile",identity,"state",request("GET","/api/state",null));
            },r->{profile=r.getJSONObject("profile");state=r.getJSONObject("state");logged=true;show("Hoy");});
        });
        content.addView(loginButton,new LinearLayout.LayoutParams(-1,dp(52)));space(content,10);
        space(content,12);content.addView(text("Nexo Inmobiliaria · Conexión segura",12,MUTED,false));
    }
    private void section(String name){space(content,14);content.addView(text(name,18,INK,true));space(content,10);}
    private void row(String title,String subtitle,Runnable open){
        LinearLayout line=horizontal();line.setPadding(dp(0),dp(12),dp(0),dp(12));
        LinearLayout words=column();words.addView(text(title,16,INK,true));space(words,4);words.addView(text(subtitle,13,MUTED,false));
        line.addView(words,new LinearLayout.LayoutParams(0,-2,1));
        if(open!=null){line.addView(text("›",25,GREEN,false));line.setOnClickListener(v->{if(!busy)open.run();});line.setContentDescription(title+", "+subtitle);}
        content.addView(line);rule(content);
    }
    private void refresh(String where){job("Actualizando cartera…",()->request("GET","/api/state",null),r->{state=r;show(where);});}
    private void show(String where){
        page=where;visit=null;sheet=null;
        if(where.equals("Hoy")){
            String date=new SimpleDateFormat("EEEE, d 'de' MMMM",new Locale("es","BO")).format(new Date());
            frame(true,"Mi jornada",date+" · "+profile.optString("name"));
            action(content,"Iniciar una visita",true,this::newVisit);
            showPendingAudio();
            section("Agenda pendiente");
            action(content,"Abrir agenda",false,this::agenda);
            int count=0;
            for(int i=0;i<rows("events").length();i++){JSONObject e=rows("events").optJSONObject(i);
                if(e!=null&&"Pendiente".equals(e.optString("status"))){row(e.optString("title"),e.optString("date").replace("T"," · "),()->eventForm(e));count++;}}
            if(count==0)content.addView(text("No tenés actividades pendientes.",14,MUTED,false));
            section("Seguimiento comercial");
            action(content,"Mis oportunidades",false,()->operations("")); 
            section("Continuar visitas");int drafts=0;
            for(int i=0;i<rows("visits").length();i++){JSONObject v=rows("visits").optJSONObject(i);
                if(v!=null&&"Borrador".equals(v.optString("status"))){row(name("clients",v.optString("clientId"),"name"),v.optString("date"),()->openVisit(v));drafts++;}}
            if(drafts==0)content.addView(text("No hay visitas por revisar.",14,MUTED,false));
        }else if(where.equals("Cuenta")){
            frame(true,"Mi cuenta",profile.optString("name"));
            content.addView(text(profile.optString("username"),17,INK,true));space(content,16);
            showPendingAudio();
            action(content,"Actualizar información",false,()->refresh("Cuenta"));
            action(content,"Cerrar sesión",false,()->job("Cerrando sesión…",()->{try{return request("POST","/api/auth/logout",obj());}finally{cookie="";}},r->{clearAttachment();profile=new JSONObject();state=new JSONObject();login();}));
        }else{
            String key=where.equals("Clientes")?"clients":where.equals("Inmuebles")?"properties":"visits";
            frame(true,where,key.equals("visits")?"Historial de tus conversaciones":"Tu cartera asignada");
            if(key.equals("clients"))action(content,"Registrar cliente",true,this::newClient);
            action(content,where.equals("Visitas")?"Nueva visita":"Actualizar",where.equals("Visitas"),where.equals("Visitas")?this::newVisit:()->refresh(where));
            for(int i=0;i<rows(key).length();i++){
                JSONObject r=rows(key).optJSONObject(i);if(r==null)continue;
                if(key.equals("visits"))row(name("clients",r.optString("clientId"),"name"),r.optString("status")+" · "+r.optString("date").replace("T"," "),()->openVisit(r));
                else if(key.equals("clients"))row(r.optString("name"),r.optString("role")+" · "+r.optString("currency")+" "+r.optString("budget",""),()->detail(r,key));
                else row(r.optString("title"),r.optString("zone")+" · "+r.optString("currency")+" "+r.optString("price",""),()->detail(r,key));
            }
            if(rows(key).length()==0)content.addView(text("Todavía no hay registros asignados.",14,MUTED,false));
        }
    }
    private String value(JSONObject record,String key){
        return record.isNull(key)?"":record.optString(key,"");
    }
    private String lines(JSONObject record,String key){
        JSONArray values=record.optJSONArray(key);if(values==null)return "";
        List<String> items=new ArrayList<>();
        for(int i=0;i<values.length();i++)items.add(values.optString(i));
        return String.join("\n",items);
    }
    private static JSONArray splitLines(String raw){
        JSONArray result=new JSONArray();
        for(String line:raw.split("[\\r\\n]+"))if(!line.trim().isEmpty())result.put(line.trim());
        return result;
    }
    private Spinner select(String label,String[] options,String current){
        content.addView(text(label,13,MUTED,true));space(content,6);
        Spinner picker=new Spinner(this);
        picker.setContentDescription(label);
        picker.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,options));
        int index=Arrays.asList(options).indexOf(current);picker.setSelection(Math.max(0,index));
        content.addView(picker,new LinearLayout.LayoutParams(-1,dp(54)));space(content,14);
        return picker;
    }
    private void newClient(){clientForm(new JSONObject());}
    private void clientForm(JSONObject r){
        boolean edit=!r.optString("id").isEmpty();String id=r.optString("id");
        page="Clientes";frame(true,edit?"Editar expediente":"Nuevo cliente","Los datos quedan en tu cartera asignada.");
        EditText fullName=field(content,"Nombre y apellido",value(r,"name"),false,false);
        EditText phone=field(content,"Teléfono",value(r,"phone"),false,false);phone.setInputType(InputType.TYPE_CLASS_PHONE);
        EditText email=field(content,"Correo electrónico",value(r,"email"),false,false);email.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        String[] roles={"Comprador","Propietario","Inquilino","Inversor"};
        Spinner type=select("Tipo de cliente",roles,value(r,"role"));
        section("Qué está buscando");
        String[] intents={"","Venta","Alquiler"},types={"","Departamento","Casa","Terreno","Oficina","Local comercial"};
        Spinner intent=select("Operación (opcional)",intents,value(r,"intent"));
        Spinner propertyType=select("Tipo de inmueble (opcional)",types,value(r,"propertyType"));
        String[] currencies={"USD","BOB"};
        Spinner currency=select("Moneda de referencia",currencies,value(r,"currency"));
        EditText budget=field(content,"Presupuesto máximo",value(r,"budget"),false,false);budget.setInputType(InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_DECIMAL);
        EditText rooms=field(content,"Dormitorios mínimos",value(r,"bedrooms"),false,false);rooms.setInputType(InputType.TYPE_CLASS_NUMBER);
        EditText zones=field(content,"Zonas de interés (una por línea)",lines(r,"zones"),false,true);
        EditText needs=field(content,"Preferencias (una por línea)",lines(r,"needs"),false,true);
        EditText notes=field(content,"Notas",value(r,"notes"),false,true);
        action(content,"Guardar cliente",true,()->{
            String n=fullName.getText().toString().trim(),tel=phone.getText().toString().trim(),mail=email.getText().toString().trim(),note=notes.getText().toString().trim();
            String role=roles[type.getSelectedItemPosition()],money=currencies[currency.getSelectedItemPosition()];
            String operation=intents[intent.getSelectedItemPosition()],property=types[propertyType.getSelectedItemPosition()];
            JSONArray zs=splitLines(zones.getText().toString()),ns=splitLines(needs.getText().toString());
            if(n.isEmpty()||n.length()>120||tel.length()>40||mail.length()>254||note.length()>4000||zs.length()>100||ns.length()>100||
                zones.length()>4000||needs.length()>4000||(!mail.isEmpty()&&!android.util.Patterns.EMAIL_ADDRESS.matcher(mail).matches())){
                notice("Revisá los datos del cliente.");return;
            }
            try{
                String rawBudget=budget.getText().toString().trim(),rawRooms=rooms.getText().toString().trim();
                Object amount=rawBudget.isEmpty()?JSONObject.NULL:Double.valueOf(rawBudget);
                Object minimum=rawRooms.isEmpty()?JSONObject.NULL:Integer.valueOf(rawRooms);
                if(amount instanceof Double&&(!Double.isFinite((Double)amount)||(Double)amount<0||(Double)amount>1e12)||
                    minimum instanceof Integer&&((Integer)minimum<0||(Integer)minimum>30)){notice("Revisá presupuesto y dormitorios.");return;}
                JSONObject body=obj("name",n,"phone",tel,"email",mail,"role",role,"currency",money,
                    "intent",operation,"propertyType",property,"budget",amount,"bedrooms",minimum,"notes",note,"needs",ns,"zones",zs);
                job("Guardando expediente…",()->request(edit?"PATCH":"POST",edit?"/api/clients/"+enc(id):"/api/clients",body),saved->refresh("Clientes"));
            }catch(NumberFormatException|JSONException e){notice("Revisá los valores del expediente.");}
        });
        action(content,"Cancelar",false,()->show("Clientes"));
    }
    private void agenda(){
        page="Hoy";frame(true,"Mi agenda","Visitas, llamadas y compromisos.");
        action(content,"Agendar actividad",true,()->eventForm(new JSONObject()));
        List<JSONObject> items=new ArrayList<>();JSONArray events=rows("events");
        for(int i=0;i<events.length();i++){JSONObject e=events.optJSONObject(i);if(e!=null)items.add(e);}
        items.sort(Comparator.comparing(e->e.optString("date")));
        for(String status:new String[]{"Pendiente","Completada","Cancelada"}){
            section(status.equals("Pendiente")?"Pendientes":status.equals("Completada")?"Completadas":"Canceladas");
            boolean found=false;
            for(JSONObject e:items)if(status.equals(e.optString("status"))){
                found=true;row(e.optString("title"),e.optString("date").replace("T"," · ")+" · "+e.optString("type","Otro"),()->eventForm(e));
            }
            if(!found)content.addView(text("Sin actividades.",14,MUTED,false));
        }
        action(content,"Volver a mi jornada",false,()->show("Hoy"));
    }
    private Spinner optionalRecord(String label,String key,String display,String current,List<String> ids){
        List<String> labels=new ArrayList<>();labels.add("Sin vincular");ids.add("");
        JSONArray list=rows(key);
        for(int i=0;i<list.length();i++){
            JSONObject r=list.optJSONObject(i);if(r!=null){ids.add(r.optString("id"));labels.add(r.optString(display));}
        }
        // Never silently clear a relationship hidden in an outdated portfolio.
        if(!current.isEmpty()&&!ids.contains(current)){ids.add(current);labels.add("Vínculo existente");}
        Spinner picker=select(label,labels.toArray(new String[0]),"");
        picker.setSelection(Math.max(0,ids.indexOf(current)));return picker;
    }
    private void eventForm(JSONObject event){
        String id=event.optString("id");boolean edit=!id.isEmpty();
        page="Hoy";frame(true,edit?"Editar actividad":"Agendar actividad","Organizá el próximo contacto.");
        EditText title=field(content,"Actividad",value(event,"title"),false,false);
        Calendar calendar=Calendar.getInstance();
        String original=value(event,"date");
        SimpleDateFormat format=new SimpleDateFormat("yyyy-MM-dd'T'HH:mm",Locale.US);format.setLenient(false);
        try{if(original.length()>=16)calendar.setTime(format.parse(original.substring(0,16)));}catch(Exception ignored){}
        TextView date=text(format.format(calendar.getTime()).replace("T"," · "),17,INK,true);content.addView(date);space(content,8);
        Runnable paint=()->date.setText(format.format(calendar.getTime()).replace("T"," · "));
        action(content,"Elegir fecha",false,()->new android.app.DatePickerDialog(this,(view,y,m,d)->{
            calendar.set(y,m,d);paint.run();},calendar.get(Calendar.YEAR),calendar.get(Calendar.MONTH),calendar.get(Calendar.DAY_OF_MONTH)).show());
        action(content,"Elegir hora",false,()->new android.app.TimePickerDialog(this,(view,h,m)->{
            calendar.set(Calendar.HOUR_OF_DAY,h);calendar.set(Calendar.MINUTE,m);paint.run();},calendar.get(Calendar.HOUR_OF_DAY),calendar.get(Calendar.MINUTE),true).show());
        String[] types={"Visita","Seguimiento","Llamada","Documentación","Otro"},statuses={"Pendiente","Completada","Cancelada"};
        Spinner type=select("Tipo",types,value(event,"type")),status=select("Estado",statuses,value(event,"status"));
        List<String> clientIds=new ArrayList<>(),propertyIds=new ArrayList<>();
        Spinner client=optionalRecord("Cliente","clients","name",value(event,"clientId"),clientIds);
        Spinner property=optionalRecord("Inmueble","properties","title",value(event,"propertyId"),propertyIds);
        EditText notes=field(content,"Notas",value(event,"notes"),false,true);
        action(content,"Guardar actividad",true,()->{
            String n=title.getText().toString().trim(),note=notes.getText().toString().trim();
            if(n.isEmpty()||n.length()>160||note.length()>4000){notice("Completá la actividad y revisá las notas.");return;}
            String dateValue=format.format(calendar.getTime()),kind=types[type.getSelectedItemPosition()],stateValue=statuses[status.getSelectedItemPosition()];
            String cid=clientIds.get(client.getSelectedItemPosition()),pid=propertyIds.get(property.getSelectedItemPosition());
            job("Guardando actividad…",()->request(edit?"PATCH":"POST",edit?"/api/events/"+enc(id):"/api/events",
                obj("title",n,"date",dateValue,"type",kind,"status",stateValue,"clientId",cid.isEmpty()?JSONObject.NULL:cid,
                    "propertyId",pid.isEmpty()?JSONObject.NULL:pid,"notes",note)),saved->job("Actualizando agenda…",()->request("GET","/api/state",null),fresh->{state=fresh;agenda();}));
        });
        action(content,"Cancelar",false,this::agenda);
    }
    private void operations(String clientId){
        page="Hoy";frame(true,"Oportunidades",clientId.isEmpty()?"Tu seguimiento comercial":name("clients",clientId,"name"));
        action(content,"Registrar oportunidad",true,()->operationForm(new JSONObject(),clientId));
        action(content,"Actualizar",false,()->job("Actualizando…",()->request("GET","/api/state",null),fresh->{state=fresh;operations(clientId);}));
        JSONArray records=rows("operations");
        for(String stage:new String[]{"Contacto","Visita","Oferta","Negociación","Cierre","Descartada"}){
            boolean found=false;
            for(int i=0;i<records.length();i++){
                JSONObject r=records.optJSONObject(i);if(r==null||!stage.equals(r.optString("stage"))||(!clientId.isEmpty()&&!clientId.equals(r.optString("clientId"))))continue;
                if(!found){section(stage);found=true;}
                String customer=name("clients",r.optString("clientId"),"name"),property=name("properties",r.optString("propertyId"),"title");
                String amount=value(r,"value");
                row(customer,property+(amount.isEmpty()?"":" · "+value(r,"currency")+" "+amount),()->operationForm(r,clientId));
            }
        }
        if(records.length()==0)content.addView(text("Todavía no hay oportunidades registradas.",14,MUTED,false));
        action(content,"Volver",false,()->show(clientId.isEmpty()?"Hoy":"Clientes"));
    }
    private void operationForm(JSONObject record,String filterClient){
        String id=record.optString("id");boolean edit=!id.isEmpty();
        if(rows("clients").length()==0||rows("properties").length()==0){notice("Necesitás un cliente y un inmueble asignados.");return;}
        page="Hoy";frame(true,edit?"Revisar oportunidad":"Nueva oportunidad","Registrá el avance y el próximo paso.");
        List<String> clientIds=new ArrayList<>(),propertyIds=new ArrayList<>();
        Spinner customer=optionalRecord("Cliente","clients","name",edit?value(record,"clientId"):filterClient,clientIds);
        Spinner property=optionalRecord("Inmueble","properties","title",value(record,"propertyId"),propertyIds);
        String[] stages={"Contacto","Visita","Oferta","Negociación","Cierre","Descartada"},currencies={"USD","BOB"};
        Spinner stage=select("Etapa comercial",stages,value(record,"stage"));
        Spinner currency=select("Moneda",currencies,value(record,"currency"));
        EditText amount=field(content,"Valor de la operación",value(record,"value"),false,false);
        amount.setInputType(InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_DECIMAL);
        EditText notes=field(content,"Contexto y próximo paso",value(record,"notes"),false,true);
        action(content,"Guardar oportunidad",true,()->{
            String cid=clientIds.get(customer.getSelectedItemPosition()),pid=propertyIds.get(property.getSelectedItemPosition());
            String nextStage=stages[stage.getSelectedItemPosition()],money=currencies[currency.getSelectedItemPosition()];
            String raw=amount.getText().toString().trim(),note=notes.getText().toString().trim();
            if(cid.isEmpty()||pid.isEmpty()||note.length()>4000){notice("Seleccioná cliente e inmueble y revisá las notas.");return;}
            try{
                Object total=raw.isEmpty()?JSONObject.NULL:Double.valueOf(raw);
                if(total instanceof Double&&(!Double.isFinite((Double)total)||(Double)total<0||(Double)total>1e12)){notice("Revisá el valor de la operación.");return;}
                JSONObject body=obj("clientId",cid,"propertyId",pid,"stage",nextStage,"currency",money,"value",total,"notes",note);
                Runnable save=()->job("Guardando oportunidad…",()->request(edit?"PATCH":"POST",edit?"/api/operations/"+enc(id):"/api/operations",body),
                    saved->job("Actualizando…",()->request("GET","/api/state",null),fresh->{state=fresh;operations(filterClient);}));
                if(nextStage.equals("Cierre")||nextStage.equals("Descartada")){
                    new AlertDialog.Builder(this).setTitle("Confirmar etapa").setMessage("Se registrará "+nextStage+". Esto no cambia la disponibilidad del inmueble ni genera facturación.")
                        .setNegativeButton("Revisar",null).setPositiveButton("Confirmar",(d,w)->save.run()).show();
                }else save.run();
            }catch(NumberFormatException|JSONException e){notice("Revisá el valor de la operación.");}
        });
        action(content,"Cancelar",false,()->operations(filterClient));
    }
    private void matches(JSONObject customer){
        String cid=customer.optString("id");
        job("Buscando inmuebles compatibles…",()->request("GET","/api/matches/"+enc(cid),null),result->{
            page="Clientes";frame(true,"Inmuebles compatibles",customer.optString("name"));
            JSONArray items=result.optJSONArray("matches");
            if(items==null||items.length()==0)content.addView(text("No encontramos inmuebles disponibles en tu cartera.",14,MUTED,false));
            else for(int i=0;i<items.length();i++){
                JSONObject item=items.optJSONObject(i);if(item==null)continue;
                JSONObject property=item.optJSONObject("property");if(property==null)continue;
                String id=property.optString("id");
                // Render only records present in the current authorized portfolio.
                JSONObject own=find("properties",id);if(own.optString("id").isEmpty())continue;
                row(own.optString("title"),value(own,"zone")+" · "+value(own,"currency")+" "+value(own,"price"),()->detail(own,"properties"));
                JSONArray reasons=item.optJSONArray("reasons"),missing=item.optJSONArray("missing");
                if(reasons!=null&&reasons.length()>0)content.addView(text(lines(item,"reasons"),13,GREEN,false));
                if(missing!=null&&missing.length()>0)content.addView(text(lines(item,"missing"),13,MUTED,false));
                space(content,12);
            }
            action(content,"Volver al cliente",false,()->detail(customer,"clients"));
        });
    }
    private void detail(JSONObject r,String key){
        frame(true,r.optString(key.equals("clients")?"name":"title"),key.equals("clients")?"Ficha del cliente":"Ficha del inmueble");
        for(String[] f:key.equals("clients")?new String[][]{{"role","Tipo"},{"phone","Teléfono"},{"email","Correo"},{"budget","Presupuesto"},{"zones","Zonas"},{"needs","Necesidades"},{"notes","Notas"}}:
            new String[][]{{"zone","Zona"},{"address","Dirección"},{"operation","Operación"},{"price","Precio"},{"currency","Moneda"},{"area","Superficie"},{"bedrooms","Dormitorios"},{"status","Estado"},{"description","Descripción"}}){
            String val=r.optString(f[0],"");if(!val.isEmpty()&&!val.equals("null"))row(f[1],val,null);
        }
        space(content,16);if(key.equals("clients")){
            action(content,"Editar expediente",true,()->clientForm(r));
            action(content,"Oportunidades del cliente",false,()->operations(r.optString("id")));
            action(content,"Buscar inmuebles compatibles",false,()->matches(r));
            attachmentSection("clients",r.optString("id"),true);
        }else{
            attachmentSection("properties",r.optString("id"),false);
        }
        action(content,"Volver",false,()->show(page));
    }
    private Spinner choices(String key,String label,String field){
        content.addView(text(label,13,MUTED,true));space(content,6);
        Spinner s=new Spinner(this);List<String> labels=new ArrayList<>();
        for(int i=0;i<rows(key).length();i++)labels.add(rows(key).optJSONObject(i).optString(field));
        ArrayAdapter<String> a=new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,labels);s.setAdapter(a);
        s.setBackground(bg(WHITE,LINE,7));content.addView(s,new LinearLayout.LayoutParams(-1,dp(54)));space(content,16);return s;
    }
    private void newVisit(){
        if(rows("clients").length()==0||rows("properties").length()==0){notice("Gerencia debe asignarte un cliente y un inmueble.");return;}
        page="Visitas";frame(true,"Nueva visita","Seleccioná el cliente y el inmueble.");
        Spinner c=choices("clients","Cliente","name"),p=choices("properties","Inmueble","title");
        action(content,"Crear visita",true,()->{
            int ci=c.getSelectedItemPosition(),pi=p.getSelectedItemPosition();
            if(ci<0||pi<0){notice("Elegí el cliente y el inmueble.");return;}
            String clientId=rows("clients").optJSONObject(ci).optString("id");
            String propertyId=rows("properties").optJSONObject(pi).optString("id");
            job("Creando visita…",()->request("POST","/api/visits",obj("clientId",clientId,"propertyId",propertyId,
                "date",new SimpleDateFormat("yyyy-MM-dd'T'HH:mm",Locale.US).format(new Date()),"transcript","")),this::openVisit);
        });
    }
    private void openVisit(JSONObject v){
        upsertVisit(v);page="Visitas";visit=v;sheet=v.optJSONObject("sheet");
        frame(true,name("clients",v.optString("clientId"),"name"),name("properties",v.optString("propertyId"),"title")+" · "+v.optString("status"));
        if("Confirmada".equals(v.optString("status"))){showConfirmedSheet(sheet);attachmentSection("visits",v.optString("id"),false);action(content,"Volver",false,()->show("Visitas"));return;}
        consent=new CheckBox(this);consent.setText("Las personas presentes autorizan la grabación.");consent.setTextColor(INK);content.addView(consent);space(content,10);
        if(v.isNull("audioId")||v.optString("audioId").isEmpty()){
            if(pendingForVisit(v.optString("id")))action(content,"Ver grabación pendiente",true,()->show("Hoy"));
            else action(content,"Grabar conversación",true,this::toggleRecord);
        }
        if(!v.optString("audioId","").isEmpty()&&!v.isNull("audioId"))action(content,value(v,"transcriptionJobId").isEmpty()?"Transcribir audio":"Consultar transcripción",false,this::transcribe);
        transcript=field(content,"Transcripción / notas",v.optString("transcript",""),false,true);
        action(content,"Guardar borrador",false,()->saveText(false));
        if(!pendingForVisit(v.optString("id")))action(content,"Preparar hoja de visita",true,()->saveText(true));
        if(sheet!=null&&!pendingForVisit(v.optString("id")))action(content,"Revisar hoja existente",false,()->{
            if(!transcript.getText().toString().trim().equals(v.optString("transcript","").trim())){notice("Guardá primero las notas. Revisá la hoja después.");return;}
            review(sheet);
        });
        attachmentSection("visits",v.optString("id"),true);
    }
    private void attachmentSection(String kind,String id,boolean writable){
        section("Documentos y fotografías");
        JSONArray files=rows("files");boolean found=false;
        for(int i=0;i<files.length();i++){
            JSONObject f=files.optJSONObject(i);if(f==null||!id.equals(f.optString("record_id")))continue;
            String mime=f.optString("mime");
            if(!Arrays.asList("application/pdf","image/jpeg","image/png","image/webp").contains(mime))continue;
            found=true;row(f.optString("filename"),mime.equals("application/pdf")?"Documento PDF · Abrir":"Fotografía · Abrir",()->openAttachment(f,kind,id));
        }
        if(!found)content.addView(text("Sin documentos adjuntos.",14,MUTED,false));
        space(content,12);
        if(writable){
            if(attachmentUri!=null&&id.equals(attachmentParent)&&kind.equals(attachmentKind)&&ownerPrefix().equals(attachmentOwner)){
                action(content,"Reintentar adjunto seleccionado",true,this::sendAttachment);
                action(content,"Descartar selección",false,()->{clearAttachment();reopenAttachment(kind,id);});
            }
            action(content,"Adjuntar foto o PDF",false,()->chooseAttachment(kind,id));
        }
    }
    private void openAttachment(JSONObject f,String kind,String id){
        if(!logged||cookie.isEmpty()||!id.equals(f.optString("record_id")))return;
        String fid=f.optString("id");
        if(!safeId(fid)){notice("Identificador de archivo inválido.");return;}
        if(preview!=null)preview.close();
        try{
            preview=new AttachmentPreview(this,BASE+"/api/files/"+enc(fid)+"/agent-preview",cookie,f.optString("mime"),f.optString("filename"));
            preview.show();
        }catch(Exception e){notice("No se pudo abrir la vista previa.");}
    }
    private void clearAttachment(){
        attachmentUri=null;attachmentKind="";attachmentParent="";attachmentOwner="";attachmentKey="";attachmentName="";attachmentMime="";
    }
    private void chooseAttachment(String kind,String id){
        if(!logged||(!kind.equals("clients")&&!kind.equals("visits"))||id.isEmpty())return;
        if(attachmentUri!=null){notice("Terminá o descartá el adjunto seleccionado antes de elegir otro.");return;}
        if(kind.equals("visits")&&transcript!=null&&visit!=null&&id.equals(visit.optString("id"))&&!transcript.getText().toString().trim().equals(visit.optString("transcript","").trim())){notice("Guardá primero la transcripción o las notas de esta visita.");return;}
        attachmentKind=kind;attachmentParent=id;attachmentOwner=ownerPrefix();
        android.content.Intent intent=new android.content.Intent(android.content.Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(android.content.Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");intent.putExtra(android.content.Intent.EXTRA_MIME_TYPES,new String[]{"application/pdf","image/jpeg","image/png","image/webp"});
        intent.addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try{startActivityForResult(intent,PICK_ATTACHMENT);}catch(Exception e){clearAttachment();notice("No se pudo abrir el selector de archivos.");}
    }
    @Override protected void onActivityResult(int code,int result,android.content.Intent data){
        super.onActivityResult(code,result,data);
        if(code!=PICK_ATTACHMENT)return;
        if(result!=RESULT_OK||data==null||data.getData()==null||!logged||!ownerPrefix().equals(attachmentOwner)){clearAttachment();return;}
        android.net.Uri uri=data.getData();
        if(!"content".equals(uri.getScheme())){clearAttachment();notice("Seleccioná un archivo desde Android.");return;}
        String mime=getContentResolver().getType(uri);
        if(!Arrays.asList("application/pdf","image/jpeg","image/png","image/webp").contains(mime)){
            clearAttachment();notice("Formato no admitido. Usá PDF, JPEG, PNG o WebP.");return;
        }
        String filename="adjunto";
        try(android.database.Cursor cursor=getContentResolver().query(uri,new String[]{android.provider.OpenableColumns.DISPLAY_NAME},null,null,null)){
            if(cursor!=null&&cursor.moveToFirst()&&!cursor.isNull(0))filename=cursor.getString(0);
        }catch(Exception ignored){}
        attachmentUri=uri;attachmentMime=mime;attachmentName=filename;attachmentKey=UUID.randomUUID().toString();
        new AlertDialog.Builder(this).setTitle("Adjuntar archivo").setMessage("Confirmá que tenés autorización para compartir este archivo con gerencia.")
            .setNegativeButton("Cancelar",(d,w)->clearAttachment()).setPositiveButton("Adjuntar",(d,w)->sendAttachment()).show();
    }
    private void reopenAttachment(String kind,String id){
        JSONObject r=find(kind,id);
        if(r.optString("id").isEmpty()){show("Hoy");return;}
        if(kind.equals("visits"))openVisit(r);else detail(r,kind);
    }
    private void sendAttachment(){
        if(!logged||attachmentUri==null||!ownerPrefix().equals(attachmentOwner)){notice("Seleccioná el archivo nuevamente.");return;}
        final android.net.Uri uri=attachmentUri;
        final String kind=attachmentKind,id=attachmentParent,key=attachmentKey,mime=attachmentMime,filename=attachmentName;
        job("Adjuntando archivo…",()->{
            ByteArrayOutputStream out=new ByteArrayOutputStream();
            try(InputStream input=getContentResolver().openInputStream(uri)){
                if(input==null)throw new ApiError("No se pudo leer el archivo.");
                byte[] buffer=new byte[8192];int n;
                while((n=input.read(buffer))!=-1){if(out.size()+n>10*1024*1024)throw new ApiError("El archivo supera 10 MB.");out.write(buffer,0,n);}
            }
            if(out.size()==0)throw new ApiError("El archivo está vacío.");
            return requestBytes("POST","/api/"+kind+"/"+enc(id)+"/agent-attachments?name="+enc(filename),out.toByteArray(),mime,key);
        },saved->{
            if(!id.equals(saved.optString("record_id"))||saved.optString("id").isEmpty()){notice("Respuesta de carga inválida.");return;}
            JSONArray files=rows("files"),updated=new JSONArray();
            for(int i=0;i<files.length();i++){JSONObject f=files.optJSONObject(i);if(f!=null&&!saved.optString("id").equals(f.optString("id")))updated.put(f);}
            updated.put(saved);state.put("files",updated);clearAttachment();reopenAttachment(kind,id);notice("Archivo adjuntado al expediente.");
        });
        // Expose the retry action before any network result; keep the same request key.
        reopenAttachment(kind,id);notice("Adjuntando archivo…");
    }
    private void toggleRecord(){
        if(recorder!=null){finishRecord();return;}
        if(!foreground){notice("Volvé a abrir Nexo antes de grabar.");return;}
        if(pendingForVisit(visit.optString("id"))){notice("Ya hay audio guardado en este dispositivo. Sincronizalo desde Hoy.");return;}
        if(!visit.isNull("audioId")&&!visit.optString("audioId").isEmpty()){notice("Esta visita ya tiene una grabación.");return;}
        if(!consent.isChecked()){notice("Confirmá el consentimiento antes de grabar.");return;}
        if(checkSelfPermission(Manifest.permission.RECORD_AUDIO)!=PackageManager.PERMISSION_GRANTED){
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},MIC);return;}
        JSONObject target=visit;
        job("Registrando autorización…",()->request("PATCH","/api/visits/"+enc(target.getString("id")),
            obj("recordingConsentAt",new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX",Locale.US).format(new Date()))),r->{
                visit=r;try{
                    if(!foreground){notice("Volvé a la visita para iniciar el micrófono.");return;}
                    recordingVisit=r.getString("id");
                    String owner=profile.getString("id"),workspace=profile.getString("workspaceId");
                    if(!safeId(owner)||!safeId(workspace)||!safeId(recordingVisit))throw new IOException("Identificador inválido");
                    recording=new File(audioFolder(),workspace+"__"+owner+"__"+recordingVisit+"__"+UUID.randomUUID()+".capture");
                    if(!recording.createNewFile())throw new IOException("No se pudo reservar el audio");
                    recorder=Build.VERSION.SDK_INT>=31?new MediaRecorder(this):new MediaRecorder();
                    recorder.setAudioSource(MediaRecorder.AudioSource.MIC);recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
                    recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);recorder.setAudioEncodingBitRate(64000);
                    recorder.setMaxFileSize(24L*1024*1024);recorder.setMaxDuration(30*60*1000);
                    recorder.setOutputFile(recording.getAbsolutePath());
                    recorder.setOnInfoListener((mr,what,extra)->{if(mr==recorder&&(what==MediaRecorder.MEDIA_RECORDER_INFO_MAX_DURATION_REACHED||what==MediaRecorder.MEDIA_RECORDER_INFO_MAX_FILESIZE_REACHED))finishRecord();});
                    recorder.setOnErrorListener((mr,what,extra)->{if(mr==recorder)finishRecord();});
                    recorder.prepare();recorder.start();
                    getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                    frame(true,"Grabando visita","Mantené Nexo abierto. La conversación se guarda al detener.");
                    action(content,"Detener y guardar",true,this::finishRecord);
                }catch(Exception e){if(recorder!=null)recorder.release();recorder=null;if(recording!=null&&recording.length()==0)recording.delete();recording=null;notice("No se pudo iniciar el micrófono.");}
            });
    }
    private File audioFolder(){
        File folder=new File(getFilesDir(),"pending-audio");
        if(!folder.exists())folder.mkdirs();
        return folder;
    }
    private static boolean safeId(String id){return id!=null&&id.matches("[A-Za-z0-9-]{1,80}");}
    private String ownerPrefix(){
        String owner=profile.optString("id"),workspace=profile.optString("workspaceId");
        return safeId(owner)&&safeId(workspace)?workspace+"__"+owner+"__":"";
    }
    private File[] ownAudio(){
        String prefix=ownerPrefix();
        if(prefix.isEmpty())return new File[0];
        File[] list=audioFolder().listFiles(f->f.isFile()&&f.getName().startsWith(prefix)&&(f.getName().endsWith(".ready")||f.getName().endsWith(".capture")));
        if(list==null)return new File[0];
        Arrays.sort(list,Comparator.comparingLong(File::lastModified));return list;
    }
    private String[] audioParts(File f){return f.getName().replaceFirst("\\.(ready|capture)$","").split("__",-1);}
    private boolean pendingForVisit(String id){
        for(File f:ownAudio()){String[] parts=audioParts(f);if(parts.length==4&&parts[2].equals(id))return true;}
        return false;
    }
    private void showPendingAudio(){
        File[] files=ownAudio();if(files.length==0)return;
        section("Grabaciones en este teléfono");
        for(File f:files){
            String[] parts=audioParts(f);if(parts.length!=4)continue;
            boolean ready=f.getName().endsWith(".ready");
            row("Visita · "+new SimpleDateFormat("dd/MM HH:mm",Locale.US).format(new Date(f.lastModified())),
                ready?"Pendiente de sincronizar":"Grabación interrumpida: puede estar incompleta",
                ready?()->syncAudio(f):()->new AlertDialog.Builder(this).setTitle("Grabación interrumpida")
                    .setMessage("El archivo está conservado, pero puede ser ilegible. Solo descartalo si confirmás que no lo necesitás.")
                    .setNegativeButton("Conservar",null).setPositiveButton("Descartar",(d,w)->{if(f.delete())show(page);else notice("No se pudo eliminar.");}).show());
        }
    }
    private void finishRecord(){
        if(recorder==null)return;
        boolean complete=false;
        try{recorder.stop();complete=true;}catch(RuntimeException e){notice("Grabación interrumpida. El archivo se conserva para revisión.");}
        finally{recorder.release();recorder=null;getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);}
        File source=recording;recording=null;recordingVisit="";
        if(source==null||!source.isFile()){notice("No se encontró el archivo de audio.");return;}
        if(!complete||source.length()<12||source.length()>25L*1024*1024){
            if(foreground)show("Hoy");notice("El audio puede estar incompleto y permanece en el dispositivo.");return;
        }
        File ready=new File(source.getParentFile(),source.getName().replaceFirst("\\.capture$",".ready"));
        if(!source.renameTo(ready)){if(foreground)show("Hoy");notice("El audio permanece en el dispositivo, pero no se pudo preparar su envío.");return;}
        if(foreground)show("Hoy");
        notice("Grabación guardada en el teléfono.");
        if(foreground)syncAudio(ready);
    }
    private void syncAudio(File f){
        String prefix=ownerPrefix();String[] parts=audioParts(f);
        if(!logged||prefix.isEmpty()||!f.getName().startsWith(prefix)||!f.getName().endsWith(".ready")||parts.length!=4||
            !safeId(parts[2])||!safeId(parts[3])||!f.isFile()||f.length()<12||f.length()>25L*1024*1024){notice("No se puede sincronizar este archivo.");return;}
        String vid=parts[2],key=parts[3];
        job("Sincronizando grabación…",()->{
            byte[] bytes=java.nio.file.Files.readAllBytes(f.toPath());
            JSONObject result=requestBytes("POST","/api/visits/"+enc(vid)+"/agent-audio",bytes,"audio/mp4",key);
            if(!vid.equals(result.optString("id"))||result.isNull("audioId")||result.optString("audioId").isEmpty())throw new IOException("Respuesta inválida");
            if(!f.delete())throw new ApiError("Audio sincronizado. El archivo local se conserva hasta el próximo intento.");
            return result;
        },v->{upsertVisit(v);if(foreground)openVisit(v);notice("Grabación sincronizada. Podés transcribirla.");});
    }
    private void upsertVisit(JSONObject v){
        JSONArray old=rows("visits");JSONArray updated=new JSONArray();boolean found=false;
        for(int i=0;i<old.length();i++){JSONObject row=old.optJSONObject(i);if(row==null)continue;
            if(v.optString("id").equals(row.optString("id"))){updated.put(v);found=true;}else updated.put(row);}
        if(!found)updated.put(v);
        try{state.put("visits",updated);}catch(JSONException ignored){}
    }
    private void transcribe(){
        JSONObject v=visit;
        if(!transcript.getText().toString().trim().equals(v.optString("transcript","").trim())){
            notice("Guardá primero las notas de esta visita.");return;
        }
        job("Consultando transcripción…",()->{
            String path="/api/visits/"+enc(v.getString("id"));
            JSONObject fresh=request("GET",path,null);
            if(!"Borrador".equals(fresh.optString("status")))throw new ApiError("La visita ya fue confirmada.");
            String audio=fresh.optString("audioId","");
            if(audio.isEmpty()||fresh.isNull("audioId"))throw new ApiError("La visita no tiene audio sincronizado.");
            String jid=value(fresh,"transcriptionJobId");
            if(jid.isEmpty()){
                jid=request("POST","/api/transcribe",obj("fileId",audio)).getString("jobId");
                fresh=request("PATCH",path,obj("transcriptionJobId",jid));
            }
            JSONObject result=request("GET","/api/transcribe/"+enc(jid),null);
            if(result.optBoolean("resumeRequired")){
                String resumed=request("POST","/api/transcribe",obj("fileId",audio)).getString("jobId");
                if(!jid.equals(resumed))fresh=request("PATCH",path,obj("transcriptionJobId",resumed));
                result=request("GET","/api/transcribe/"+enc(resumed),null);
            }
            return obj("visit",fresh,"result",result);
        },r->{
            JSONObject fresh=r.getJSONObject("visit"),result=r.getJSONObject("result");
            openVisit(fresh);
            String status=result.optString("status");
            if(status.equals("completed")){
                String converted=result.optString("text");
                if(converted.trim().isEmpty()){notice("No se detectó texto en el audio.");return;}
                new AlertDialog.Builder(this).setTitle("Transcripción disponible")
                    .setMessage("¿Incorporar el texto de la grabación? Reemplazará las notas y la hoja anterior de esta visita.")
                    .setNegativeButton("Conservar notas",null).setPositiveButton("Incorporar",(d,w)->job("Guardando transcripción…",()->{
                        String path="/api/visits/"+enc(fresh.getString("id"));
                        JSONObject current=request("GET",path,null);
                        if(!value(current,"audioId").equals(value(fresh,"audioId"))||
                           !value(current,"transcriptionJobId").equals(value(fresh,"transcriptionJobId"))||
                           !value(current,"transcript").equals(value(fresh,"transcript"))||
                           !Objects.equals(String.valueOf(current.opt("sheet")),String.valueOf(fresh.opt("sheet"))))
                            throw new ApiError("La visita cambió. Actualizala antes de incorporar el texto.");
                        return request("PATCH",path,obj("transcript",converted,"transcriptSource","audio","transcriptionJobId",JSONObject.NULL,"sheet",JSONObject.NULL));
                    },saved->{openVisit(saved);notice("Transcripción guardada.");})).show();
            }else if(status.equals("error")){
                if(result.optBoolean("outcomeUnknown"))notice("Resultado incierto. Audio conservado; no se reenviará automáticamente.");
                else new AlertDialog.Builder(this).setTitle("No se pudo transcribir")
                    .setMessage("La grabación sigue guardada. Podés conservar el trabajo o liberar la referencia para intentar de nuevo.")
                    .setNegativeButton("Conservar",null).setPositiveButton("Liberar referencia",(d,w)->job("Actualizando visita…",()->request("PATCH","/api/visits/"+enc(fresh.getString("id")),obj("transcriptionJobId",JSONObject.NULL)),this::openVisit)).show();
            }else notice("Transcripción pendiente. Podés seguir trabajando y volver a consultarla.");
        });
    }
    private void saveText(boolean analyse){
        JSONObject v=visit;String value=transcript.getText().toString().trim();
        if(analyse&&value.length()<15){notice("Agregá una transcripción de al menos 15 caracteres.");return;}
        if(analyse&&pendingForVisit(v.optString("id"))){notice("Sincronizá primero la grabación.");return;}
        boolean changed=!value.equals(v.optString("transcript","").trim());
        Runnable save=()->job(analyse?"Preparando hoja…":"Guardando…",()->{
            String path="/api/visits/"+enc(v.getString("id"));
            JSONObject patch=obj("transcript",value);
            if(changed)patch.put("sheet",JSONObject.NULL);
            JSONObject saved=request("PATCH",path,patch);
            if(!analyse)return obj("visit",saved);
            JSONObject generated=request("POST","/api/analyse",obj("text",value));
            JSONObject updated=request("PATCH",path,obj("sheet",generated.getJSONObject("sheet"),"method",generated.optString("method")));
            return obj("visit",updated);
        },r->{JSONObject saved=r.getJSONObject("visit");openVisit(saved);if(analyse&&sheet!=null)review(sheet);});
        if(v.optJSONObject("sheet")!=null&&(analyse||changed)){
            new AlertDialog.Builder(this).setTitle("Actualizar hoja")
                .setMessage(analyse?"Se reemplazará el borrador de la hoja con un nuevo análisis.":"Al cambiar la transcripción se descartará la hoja anterior. Podrás preparar otra.")
                .setNegativeButton("Cancelar",null).setPositiveButton("Continuar",(d,w)->save.run()).show();
        }else save.run();
    }
    private static final String[][] SHEET_FIELDS={{"summary","Resumen"},{"needs","Necesidades"},{"zones","Zonas"},{"likes","Le gustó"},{"objections","Objeciones"},{"questions","Preguntas"},{"agreements","Acuerdos"},{"nextStep","Próximo paso"},{"followUp","Fecha de seguimiento (AAAA-MM-DD)"}};
    private boolean listField(String key){return Arrays.asList("needs","zones","likes","objections","questions","agreements").contains(key);}
    private Object sheetAmount(String raw){
        if(raw.trim().isEmpty())return JSONObject.NULL;
        double n=Double.parseDouble(raw.trim());
        if(!Double.isFinite(n)||n<=0||n>1e12)throw new NumberFormatException();
        return n;
    }
    private void showConfirmedSheet(JSONObject draft){
        if(draft==null){content.addView(text("Hoja confirmada",16,INK,true));return;}
        for(String[] field:SHEET_FIELDS){
            String value=listField(field[0])?lines(draft,field[0]):value(draft,field[0]);
            if(!value.isEmpty())row(field[1],value,null);
        }
        String currency=value(draft,"currency");String suffix=currency.isEmpty()?" · moneda no indicada":" "+currency;
        if(!value(draft,"budget").isEmpty())row("Presupuesto",value(draft,"budget")+suffix,null);
        if(!value(draft,"offer").isEmpty())row("Oferta",value(draft,"offer")+suffix,null);
        if(!value(draft,"interest").isEmpty())row("Interés",value(draft,"interest"),null);
        space(content,12);
        content.addView(text("Hoja confirmada · solo lectura",13,MUTED,true));
    }
    private void review(JSONObject draft){
        JSONObject target=visit;
        if(target==null||pendingForVisit(target.optString("id"))){notice("Sincronizá primero la grabación.");return;}
        frame(true,"Revisar hoja","Verificá lo conversado antes de incorporarlo al historial.");
        if("automatic".equals(target.optString("method")))content.addView(text("Borrador organizado desde el texto, sin análisis de IA.",13,MUTED,false));
        else if("ai".equals(target.optString("method")))content.addView(text("Borrador preparado con IA. Confirmá cada dato.",13,MUTED,false));
        space(content,12);
        LinkedHashMap<String,EditText> edits=new LinkedHashMap<>();
        for(String[] f:SHEET_FIELDS){
            String initial=listField(f[0])?lines(draft,f[0]):value(draft,f[0]);
            edits.put(f[0],field(content,f[1],initial,false,!f[0].equals("followUp")));
        }
        section("Condiciones comerciales");
        EditText budget=field(content,"Presupuesto",value(draft,"budget"),false,false);
        budget.setInputType(InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_DECIMAL);
        EditText offer=field(content,"Oferta",value(draft,"offer"),false,false);
        offer.setInputType(InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_DECIMAL);
        String[] currencies={"No indicada","USD","BOB"},interests={"No indicado","Alto","Medio","Bajo"};
        Spinner currency=select("Moneda",currencies,value(draft,"currency")),interest=select("Interés expresado",interests,value(draft,"interest"));
        CheckBox apply=new CheckBox(this);apply.setText("Actualizar preferencias y presupuesto del cliente");content.addView(apply);
        CheckBox follow=new CheckBox(this);follow.setText("Crear seguimiento en agenda");content.addView(follow);space(content,12);
        java.util.function.Function<Boolean,Runnable> operation=confirm->()->{
            try{
                JSONObject edited=new JSONObject();
                for(Map.Entry<String,EditText> e:edits.entrySet()){
                    String val=e.getValue().getText().toString().trim(),key=e.getKey();
                    if(listField(key)){
                        JSONArray a=splitLines(val);
                        if(a.length()>30){notice("Cada lista admite hasta 30 elementos.");return;}
                        for(int i=0;i<a.length();i++)if(a.optString(i).length()>1000){notice("Una entrada de la hoja es demasiado larga.");return;}
                        edited.put(key,a);
                    }else{
                        if(val.length()>2000){notice("Revisá la extensión de los campos.");return;}
                        edited.put(key,val.isEmpty()?JSONObject.NULL:val);
                    }
                }
                edited.put("budget",sheetAmount(budget.getText().toString()));edited.put("offer",sheetAmount(offer.getText().toString()));
                edited.put("currency",currency.getSelectedItemPosition()==0?JSONObject.NULL:currencies[currency.getSelectedItemPosition()]);
                edited.put("interest",interest.getSelectedItemPosition()==0?JSONObject.NULL:interests[interest.getSelectedItemPosition()]);
                String date=value(edited,"followUp");
                if(!date.isEmpty()){
                    SimpleDateFormat dateFormat=new SimpleDateFormat("yyyy-MM-dd",Locale.US);dateFormat.setLenient(false);
                    if(!date.matches("[0-9]{4}-[0-9]{2}-[0-9]{2}")||!date.equals(dateFormat.format(dateFormat.parse(date)))){notice("Revisá la fecha de seguimiento.");return;}
                }
                String id=target.getString("id");
                if(!confirm){
                    job("Guardando borrador…",()->request("PATCH","/api/visits/"+enc(id),obj("sheet",edited)),saved->{openVisit(saved);notice("Borrador guardado.");});
                    return;
                }
                boolean update=apply.isChecked(),create=follow.isChecked();
                if(update&&!edited.isNull("budget")&&edited.isNull("currency")){notice("Confirmá la moneda del presupuesto.");return;}
                if(create&&(date.isEmpty()||edited.isNull("nextStep"))){notice("Completá fecha y próximo paso.");return;}
                new AlertDialog.Builder(this).setTitle("Confirmar visita").setMessage("La hoja quedará en el historial de gerencia y ya no podrá editarse.")
                    .setNegativeButton("Revisar",null).setPositiveButton("Confirmar",(d,w)->job("Confirmando…",()->request("POST","/api/visits/"+enc(id)+"/confirm",
                        obj("sheet",edited,"updateClient",update,"createFollowUp",create)),saved->{openVisit(saved);notice("Hoja confirmada.");})).show();
            }catch(NumberFormatException|JSONException|java.text.ParseException e){notice("Revisá los importes y la fecha de seguimiento.");}
        };
        action(content,"Guardar borrador",false,operation.apply(false));
        action(content,"Confirmar hoja",true,operation.apply(true));
        action(content,"Volver a la visita",false,()->openVisit(target));
    }
    @Override public void onRequestPermissionsResult(int code,String[] p,int[] r){super.onRequestPermissionsResult(code,p,r);if(code==MIC)notice(r.length==1&&r[0]==PackageManager.PERMISSION_GRANTED?"Micrófono autorizado. Tocá Grabar conversación.":"Permiso de micrófono denegado.");}
    @Override public void onBackPressed(){if(recorder!=null||busy){notice("Terminá la operación actual.");return;}if(logged)show("Hoy");else super.onBackPressed();}
    @Override protected void onStart(){super.onStart();foreground=true;}
    @Override protected void onStop(){foreground=false;if(preview!=null){preview.close();preview=null;}super.onStop();if(recorder!=null)finishRecord();}
    @Override protected void onDestroy(){destroyed=true;if(recorder!=null){try{recorder.stop();}catch(Exception ignored){}recorder.release();recorder=null;}io.shutdown();super.onDestroy();}
}
