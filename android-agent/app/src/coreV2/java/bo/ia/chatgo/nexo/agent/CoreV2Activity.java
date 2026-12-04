package bo.ia.chatgo.nexo.agent;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.widget.*;
import org.json.*;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class CoreV2Activity extends Activity {
    private static final int INK=0xff203732,GREEN=0xff164d45,PAPER=0xfff5f4ef,WHITE=0xffffffff,
        MUTED=0xff52645e,LINE=0xffdce1d9;
    private static final String[] KINDS={"clients","properties","visits","events","operations"};
    private static final String[] LABELS={"Clientes","Inmuebles","Visitas","Agenda","Oportunidades"};
    private final CoreV2Api api=new CoreV2Api();
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private final Handler ui=new Handler(Looper.getMainLooper());
    private JSONObject profile;
    private JSONObject pendingCreate;
    private String pendingKey="";
    private JSONObject pendingVisit;
    private static final int PICK_DOCUMENT=71;
    private String pickingRecord="",pickingOwner="";
    private PendingDocument pendingDocument;
    private static final class PendingDocument{
        final String record,owner,key=java.util.UUID.randomUUID().toString(),mime,filename;
        final android.net.Uri uri;byte[] bytes;
        PendingDocument(String record,String owner,android.net.Uri uri,String mime,String filename){this.record=record;this.owner=owner;this.uri=uri;this.mime=mime;this.filename=filename;}
    }
    private String pendingVisitKey="";
    private final java.util.Map<String,JSONObject> commercialPending=new java.util.HashMap<>();
    private final java.util.Map<String,String> commercialKeys=new java.util.HashMap<>();
    private LinearLayout root,body;
    private TextView status;
    private int selected=0;
    private boolean busy=false,destroyed=false,foreground=false,recheck=false;
    interface Work{JSONObject run()throws Exception;}
    interface Result{void accept(JSONObject result)throws Exception;}

    @Override public void onCreate(Bundle saved){
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        getWindow().setStatusBarColor(GREEN);
        getWindow().setNavigationBarColor(PAPER);
        login();
    }
    private int dp(int n){return (int)(getResources().getDisplayMetrics().density*n+.5f);}
    private TextView text(String value,int size,int color,boolean bold){
        TextView t=new TextView(this);t.setText(value);t.setTextSize(size);t.setTextColor(color);
        t.setLineSpacing(dp(3),1);if(bold)t.setTypeface(Typeface.DEFAULT,Typeface.BOLD);return t;
    }
    private LinearLayout column(){LinearLayout v=new LinearLayout(this);v.setOrientation(LinearLayout.VERTICAL);return v;}
    private void gap(LinearLayout v,int h){v.addView(new View(this),new LinearLayout.LayoutParams(1,dp(h)));}
    private void rule(){View line=new View(this);line.setBackgroundColor(LINE);body.addView(line,new LinearLayout.LayoutParams(-1,dp(1)));}
    private GradientDrawable surface(int color,int border){
        GradientDrawable d=new GradientDrawable();d.setColor(color);d.setCornerRadius(dp(7));
        if(border!=0)d.setStroke(dp(1),border);return d;
    }
    private Button action(String label,boolean primary,Runnable click){
        Button b=new Button(this);b.setText(label);b.setAllCaps(false);b.setTextSize(15);b.setMinHeight(dp(48));
        b.setTextColor(primary?WHITE:GREEN);b.setBackground(surface(primary?GREEN:WHITE,primary?0:LINE));
        b.setOnClickListener(v->{if(!busy)click.run();});
        body.addView(b,new LinearLayout.LayoutParams(-1,dp(52)));gap(body,10);return b;
    }
    private void frame(String title,String sub,boolean signed){
        root=column();root.setBackgroundColor(PAPER);
        root.setOnApplyWindowInsetsListener((v,insets)->{
            if(Build.VERSION.SDK_INT>=30){
                android.graphics.Insets i=insets.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                v.setPadding(i.left,i.top,i.right,i.bottom);
            }else v.setPadding(insets.getSystemWindowInsetLeft(),insets.getSystemWindowInsetTop(),insets.getSystemWindowInsetRight(),insets.getSystemWindowInsetBottom());
            return insets;
        });
        LinearLayout mast=new LinearLayout(this);mast.setGravity(Gravity.CENTER_VERTICAL);
        mast.setBackgroundColor(GREEN);mast.setPadding(dp(20),0,dp(20),0);
        mast.addView(text("nexo.",27,WHITE,true),new LinearLayout.LayoutParams(0,-2,1));
        mast.addView(text("CORE V2 · PRUEBA",11,0xffc3d7ce,true));
        root.addView(mast,new LinearLayout.LayoutParams(-1,dp(64)));
        if(signed){
            LinearLayout tabs=new LinearLayout(this);tabs.setGravity(Gravity.CENTER_VERTICAL);
            tabs.setBackgroundColor(WHITE);
            HorizontalScrollView scroll=new HorizontalScrollView(this);scroll.setHorizontalScrollBarEnabled(false);
            for(int i=0;i<KINDS.length;i++){
                final int index=i;
                TextView tab=text(LABELS[i],14,i==selected?GREEN:MUTED,i==selected);
                tab.setGravity(Gravity.CENTER);tab.setPadding(dp(16),0,dp(16),0);
                tab.setOnClickListener(v->{if(!busy){selected=index;load("");}});
                tabs.addView(tab,new LinearLayout.LayoutParams(-2,dp(48)));
            }
            scroll.addView(tabs);root.addView(scroll);
        }
        ScrollView scroll=new ScrollView(this);scroll.setFillViewport(true);
        body=column();body.setPadding(dp(20),dp(22),dp(20),dp(22));scroll.addView(body);
        root.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
        body.addView(text(title,28,INK,true));gap(body,7);body.addView(text(sub,14,MUTED,false));gap(body,18);
        status=text("",14,MUTED,false);body.addView(status);
        setContentView(root);root.requestApplyInsets();
    }
    private EditText field(String name,boolean secret){
        body.addView(text(name,13,MUTED,true));gap(body,6);
        EditText e=new EditText(this);e.setTextColor(INK);e.setSingleLine(true);e.setSaveEnabled(false);
        e.setInputType(InputType.TYPE_CLASS_TEXT|(secret?InputType.TYPE_TEXT_VARIATION_PASSWORD:InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS));
        if(secret)e.setTransformationMethod(android.text.method.PasswordTransformationMethod.getInstance());
        e.setBackground(surface(WHITE,LINE));e.setPadding(dp(12),dp(10),dp(12),dp(10));
        body.addView(e,new LinearLayout.LayoutParams(-1,-2));gap(body,15);return e;
    }
    private void task(String label,Work work,Result result){
        if(busy||destroyed)return;busy=true;status.setText(label);
        worker.execute(()->{
            try{
                JSONObject data=work.run();
                ui.post(()->{
                    if(destroyed)return;busy=false;
                    if(!foreground){recheck=profile!=null;return;}
                    if(recheck&&profile!=null){recheck=false;load("");return;}
                    try{result.accept(data);}catch(Exception e){error(null);}
                });
            }catch(Exception e){
                ui.post(()->{if(destroyed)return;busy=false;
                    if(e instanceof CoreV2Api.Failure&&((CoreV2Api.Failure)e).status==401){
                        profile=null;recheck=false;login();status.setText("Sesión no válida. Volvé a ingresar.");
                    }else error(e instanceof CoreV2Api.Failure?e.getMessage():null);
                });
            }
        });
    }
    private void error(String message){
        status.setText(message==null?"No se pudo consultar Core v2. Revisá la conexión y el servidor de prueba.":message);
    }
    private void login(){
        profile=null;recheck=false;pendingCreate=null;pendingKey="";pendingVisit=null;pendingVisitKey="";commercialPending.clear();commercialKeys.clear();pendingDocument=null;pickingRecord="";pickingOwner="";
        frame("Tu cartera","Laboratorio Core v2 · clientes y visitas.",false);
        EditText name=field("Usuario",false),pass=field("Contraseña",true);
        action("Iniciar sesión",true,()->{
            String u=name.getText().toString().trim(),p=pass.getText().toString();
            if(u.isEmpty()||p.isEmpty()){status.setText("Completá el usuario y la contraseña.");return;}
            pass.setText("");
            task("Conectando…",()->api.login(u,p),user->{profile=user;selected=0;load("");});
        });
        gap(body,8);body.addView(text("Esta variante no sustituye a Nexo Agente actual.",13,MUTED,false));
    }
    private void load(String cursor){
        if(profile==null){login();return;}
        final int index=selected;final String kind=KINDS[index];
        frame(LABELS[index],profile.optString("name")+" · Consulta de cartera",true);
        task("Consultando…",()->api.page(kind,cursor),r->{
            JSONArray records=r.getJSONArray("items");
            frame(LABELS[index],profile.optString("name")+" · Consulta de cartera",true);
            if(kind.equals("clients")){
                action(pendingCreate==null?"Registrar cliente":"Revisar alta pendiente",true,()->clientForm(null,cursor));
                if(pendingDocument!=null)action("Revisar adjunto pendiente",false,()->documents(pendingDocument.record,"",cursor,true));
            }
            if(kind.equals("visits"))action(pendingVisit==null?"Registrar visita":"Revisar visita pendiente",true,()->beginVisit(cursor));
            if(kind.equals("events")||kind.equals("operations"))action(commercialPending.containsKey(kind)?"Revisar registro pendiente":kind.equals("events")?"Agendar actividad":"Nueva oportunidad",true,()->beginCommercial(kind,cursor));
            if(records.length()==0)body.addView(text("No hay expedientes asignados en esta página.",15,MUTED,false));
            for(int i=0;i<records.length();i++){
                JSONObject record=records.getJSONObject(i);showRow(kind,record,cursor);
            }
            gap(body,15);
            if(!r.isNull("nextCursor"))action("Ver más expedientes",true,()->load(r.optString("nextCursor")));
            if(!cursor.isEmpty())action("Volver al inicio de la cartera",false,()->load(""));
            action("Actualizar",false,()->load(cursor));action("Cerrar sesión",false,this::logout);
        });
        // Retry and exit remain available when a request fails.
        action("Reintentar consulta",false,()->load(cursor));action("Cerrar sesión",false,this::logout);
    }
    private String value(JSONObject r,String key){return r.isNull(key)?"":r.optString(key,"");}
    private String title(String kind,JSONObject r){
        String key=kind.equals("clients")?"name":kind.equals("properties")||kind.equals("events")?"title":"date";
        String v=value(r,key);
        if(kind.equals("operations"))return value(r,"stage").isEmpty()?"Oportunidad":value(r,"stage");
        return v.isEmpty()?"Expediente":kind.equals("visits")?v.replace("T"," · "):v;
    }
    private String subtitle(String kind,JSONObject r){
        if(kind.equals("clients"))return value(r,"role");
        if(kind.equals("properties"))return value(r,"zone")+" · "+value(r,"currency")+" "+value(r,"price");
        if(kind.equals("events"))return value(r,"date").replace("T"," · ")+" · "+value(r,"status");
        if(kind.equals("operations"))return value(r,"notes");
        return value(r,"status");
    }
    private void showRow(String kind,JSONObject record,String cursor){
        LinearLayout row=column();row.setPadding(0,dp(14),0,dp(14));
        row.addView(text(title(kind,record),16,INK,true));gap(row,4);
        TextView description=text(subtitle(kind,record),13,MUTED,false);description.setMaxLines(2);row.addView(description);
        row.setFocusable(true);row.setClickable(true);
        row.setOnClickListener(v->{if(!busy){if(kind.equals("clients"))openClient(record.optString("id"),cursor);else if(kind.equals("visits"))openVisit(record.optString("id"),cursor);else if(kind.equals("events")||kind.equals("operations"))openCommercial(kind,record.optString("id"),cursor);else detail(kind,record,cursor);}});
        body.addView(row,new LinearLayout.LayoutParams(-1,-2));rule();
    }
    private void openClient(String id,String cursor){
        task("Consultando expediente…",()->api.client(id),result->clientForm(result,cursor));
    }
    private void detail(String kind,JSONObject record,String cursor){
        frame(title(kind,record),subtitle(kind,record),true);
        String[][] fields;
        switch(kind){
            case "clients":fields=new String[][]{{"phone","Teléfono"},{"email","Correo"},{"role","Tipo"},{"budget","Presupuesto"},{"currency","Moneda"},{"zones","Zonas"},{"needs","Preferencias"},{"notes","Notas"}};break;
            case "properties":fields=new String[][]{{"zone","Zona"},{"address","Dirección"},{"operation","Operación"},{"price","Precio"},{"currency","Moneda"},{"status","Estado"},{"description","Descripción"}};break;
            case "events":fields=new String[][]{{"date","Fecha"},{"type","Tipo"},{"status","Estado"},{"notes","Notas"}};break;
            case "operations":fields=new String[][]{{"stage","Etapa"},{"value","Importe"},{"currency","Moneda"},{"notes","Contexto"}};break;
            default:fields=new String[][]{{"date","Fecha"},{"status","Estado"},{"transcript","Transcripción"}};
        }
        for(String[] f:fields){
            String val=value(record,f[0]);
            if(record.opt(f[0]) instanceof JSONArray){
                JSONArray items=record.optJSONArray(f[0]);StringBuilder builder=new StringBuilder();
                for(int i=0;i<items.length();i++){if(i>0)builder.append("\n");builder.append(items.optString(i));}val=builder.toString();
            }
            if(val.isEmpty())continue;
            body.addView(text(f[1],13,MUTED,true));gap(body,5);body.addView(text(val,16,INK,false));gap(body,17);
        }
        if(kind.equals("clients")||kind.equals("properties"))action("Documentos y fotografías",false,()->documents(record.optString("id"),"",cursor,kind.equals("clients")));
        if(kind.equals("visits")&&record.optJSONObject("sheet")!=null){String summary=record.optJSONObject("sheet").optString("summary","");if(!summary.isEmpty()){body.addView(text("Hoja de visita",13,MUTED,true));body.addView(text(summary,16,INK,false));gap(body,14);}}
        action("Volver a la cartera",false,()->load(cursor));
        action("Cerrar sesión",false,this::logout);
    }
    private EditText contactField(String label,String value,int max,boolean multiline,int inputType){
        body.addView(text(label,13,MUTED,true));gap(body,6);
        EditText e=new EditText(this);e.setTextColor(INK);e.setSaveEnabled(false);
        e.setInputType(inputType|(multiline?InputType.TYPE_TEXT_FLAG_MULTI_LINE:0));
        if(multiline){e.setMinLines(4);e.setGravity(Gravity.TOP);}else e.setSingleLine(true);
        e.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(max)});
        e.setText(value);e.setBackground(surface(WHITE,LINE));e.setPadding(dp(12),dp(10),dp(12),dp(10));
        body.addView(e,new LinearLayout.LayoutParams(-1,-2));gap(body,15);return e;
    }
    private Spinner choose(String label,String[] values){
        body.addView(text(label,13,MUTED,true));
        Spinner s=new Spinner(this);
        s.setContentDescription(label);
        s.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,values));
        body.addView(s,new LinearLayout.LayoutParams(-1,dp(48)));gap(body,12);return s;
    }
    private void clientForm(JSONObject envelope,String cursor){
        boolean edit=envelope!=null;
        if(!edit&&pendingCreate!=null){
            frame("Alta pendiente","No se confirmó la respuesta del servidor. Reintentá la misma solicitud para evitar duplicados.",true);
            body.addView(text(pendingCreate.optString("name"),18,INK,true));gap(body,12);
            action("Reintentar el mismo registro",true,()->submitCreate(cursor));
            action("Volver a la cartera",false,()->load(cursor));
            action("Descartar referencia de alta",false,()->new AlertDialog.Builder(this).setTitle("Descartar referencia")
                .setMessage("El cliente podría haberse guardado. Consultá la cartera antes de crear otro registro.")
                .setNegativeButton("Conservar",null).setPositiveButton("Descartar",(d,w)->{pendingCreate=null;pendingKey="";load("");}).show());
            return;
        }
        JSONObject record=edit?envelope.optJSONObject("item"):new JSONObject();
        if(record==null){error(null);return;}
        String id=record.optString("id");long revision=edit?envelope.optLong("revision",0):0;
        frame(edit?"Editar contacto":"Registrar cliente",edit?value(record,"role")+" · "+value(record,"currency"):"El cliente quedará en tu cartera.",true);
        EditText name=contactField("Nombre y apellido",value(record,"name"),120,false,InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_CAP_WORDS);
        EditText phone=contactField("Teléfono",value(record,"phone"),60,false,InputType.TYPE_CLASS_PHONE);
        EditText mail=contactField("Correo",value(record,"email"),254,false,InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        EditText notes=contactField("Notas",value(record,"notes"),4000,true,InputType.TYPE_CLASS_TEXT);
        String[] roles={"Comprador","Propietario","Inquilino","Inversor"},currencies={"USD","BOB"};
        Spinner type=edit?null:choose("Tipo de cliente",roles),currency=edit?null:choose("Moneda de referencia",currencies);
        if(edit){
            gap(body,8);body.addView(text("Los datos comerciales y la asignación permanecen sin cambios.",13,MUTED,false));
        }
        gap(body,12);
        action("Guardar expediente",true,()->{
            String n=name.getText().toString().trim(),m=mail.getText().toString().trim();
            if(n.isEmpty()||(!m.isEmpty()&&!android.util.Patterns.EMAIL_ADDRESS.matcher(m).matches())){
                status.setText("Revisá el nombre y correo.");return;
            }
            try{
                JSONObject data=new JSONObject().put("name",n).put("phone",phone.getText().toString().trim())
                    .put("email",m).put("notes",notes.getText().toString().trim());
                if(edit){
                    task("Guardando contacto…",()->api.editClient(id,revision,data),saved->{
                        detail("clients",saved.getJSONObject("item"),cursor);
                    });
                }else{
                    data.put("role",roles[type.getSelectedItemPosition()]).put("currency",currencies[currency.getSelectedItemPosition()]);
                    pendingCreate=data;pendingKey=java.util.UUID.randomUUID().toString();
                    submitCreate(cursor);
                }
            }catch(JSONException e){error("Revisá los datos del expediente.");}
        });
        if(edit)action("Documentos y fotografías",false,()->new AlertDialog.Builder(this).setTitle("Abrir adjuntos")
            .setMessage("Los cambios de contacto que no hayas guardado se descartarán.").setNegativeButton("Cancelar",null)
            .setPositiveButton("Abrir",(d,w)->documents(id,"",cursor,true)).show());
        if(edit)action("Recargar versión del servidor",false,()->new AlertDialog.Builder(this)
            .setTitle("Recargar expediente").setMessage("Se descartarán los cambios que todavía no guardaste.")
            .setNegativeButton("Cancelar",null).setPositiveButton("Recargar",(d,w)->openClient(id,cursor)).show());
        action("Volver a la cartera",false,()->load(cursor));
    }
    private void submitCreate(String cursor){
        if(pendingCreate==null||pendingKey.isEmpty())return;
        final JSONObject data=pendingCreate;final String key=pendingKey;
        // Keep the exact payload and key until the server confirms success.
        frame("Registrando cliente",data.optString("name"),true);
        action("Reintentar el mismo registro",true,()->submitCreate(cursor));
        action("Volver a la cartera",false,()->load(cursor));
        task("Guardando expediente…",()->api.createClient(data,key),saved->{
            pendingCreate=null;pendingKey="";
            detail("clients",saved.getJSONObject("item"),cursor);
        });
    }
    private void beginVisit(String cursor){
        if(pendingVisit!=null){
            frame("Visita pendiente","No se confirmó la respuesta. Conservá la misma solicitud para no duplicar la visita.",true);
            action("Reintentar registro",true,()->submitVisit(cursor));
            action("Volver a visitas",false,()->load(cursor));
            action("Descartar referencia",false,()->new AlertDialog.Builder(this).setTitle("Descartar referencia")
                .setMessage("La visita podría estar guardada. Consultá el historial antes de crear otra.")
                .setNegativeButton("Conservar",null).setPositiveButton("Descartar",(d,w)->{pendingVisit=null;pendingVisitKey="";load("");}).show());
            return;
        }
        pickVisitLink("clients","",cursor,null);
    }
    private void pickVisitLink(String kind,String after,String cursor,JSONObject client){
        frame(kind.equals("clients")?"Elegir cliente":"Elegir inmueble",kind.equals("clients")?"Seleccioná un cliente de tu cartera.":client.optString("name"),true);
        action("Cancelar",false,()->load(cursor));
        task("Consultando cartera…",()->api.page(kind,after),result->{
            JSONArray items=result.getJSONArray("items");
            frame(kind.equals("clients")?"Elegir cliente":"Elegir inmueble",kind.equals("clients")?"Seleccioná un cliente de tu cartera.":client.optString("name"),true);
            if(items.length()==0)body.addView(text("No hay registros asignados en esta página.",14,MUTED,false));
            for(int i=0;i<items.length();i++){
                JSONObject item=items.getJSONObject(i);
                LinearLayout row=column();row.setPadding(0,dp(14),0,dp(14));
                row.addView(text(title(kind,item),16,INK,true));row.addView(text(subtitle(kind,item),13,MUTED,false));
                row.setFocusable(true);row.setClickable(true);
                row.setOnClickListener(v->{if(!busy){if(kind.equals("clients"))pickVisitLink("properties","",cursor,item);else visitForm(null,client,item,cursor);}});
                body.addView(row);rule();
            }
            gap(body,14);
            if(!result.isNull("nextCursor"))action("Ver más",true,()->pickVisitLink(kind,result.optString("nextCursor"),cursor,client));
            if(!after.isEmpty())action("Primera página",false,()->pickVisitLink(kind,"",cursor,client));
            action("Cancelar",false,()->load(cursor));
        });
    }
    private void openVisit(String id,String cursor){
        task("Consultando visita…",()->api.visit(id),result->visitForm(result,null,null,cursor));
    }
    private void visitForm(JSONObject envelope,JSONObject client,JSONObject property,String cursor){
        boolean edit=envelope!=null;
        JSONObject item=edit?envelope.optJSONObject("item"):new JSONObject();
        if(item==null){error(null);return;}
        String id=item.optString("id");long revision=edit?envelope.optLong("revision",0):0;
        if(edit&&(!"Borrador".equals(item.optString("status"))||!item.isNull("sheet")||!value(item,"audioId").isEmpty()||!value(item,"transcriptionJobId").isEmpty())){
            detail("visits",item,cursor);return;
        }
        frame(edit?"Editar visita":"Registrar visita",edit?"Borrador de visita":client.optString("name")+" · "+property.optString("title"),true);
        // Use explicit Bolivia civil time, not the device's potentially different timezone.
        java.util.TimeZone tz=java.util.TimeZone.getTimeZone("America/La_Paz");
        java.text.SimpleDateFormat fmt=new java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm",java.util.Locale.US);
        fmt.setTimeZone(tz);fmt.setLenient(false);
        java.util.Calendar date=java.util.Calendar.getInstance(tz);
        if(edit){
            String old=value(item,"date");
            try{if(old.length()<16)throw new java.text.ParseException("Fecha",0);
                date.setTime(fmt.parse(old.substring(0,16)));
            }catch(Exception e){error("Fecha existente incompatible. Consultá a gerencia.");action("Volver",false,()->load(cursor));return;}
        }
        TextView dateText=text(fmt.format(date.getTime()).replace("T"," · "),17,INK,true);
        body.addView(dateText);gap(body,8);
        boolean[] dateChanged={false};
        Runnable paint=()->{dateChanged[0]=true;dateText.setText(fmt.format(date.getTime()).replace("T"," · "));};
        action("Elegir fecha",false,()->new android.app.DatePickerDialog(this,(v,y,m,d)->{date.set(y,m,d);paint.run();},date.get(java.util.Calendar.YEAR),date.get(java.util.Calendar.MONTH),date.get(java.util.Calendar.DAY_OF_MONTH)).show());
        action("Elegir hora",false,()->new android.app.TimePickerDialog(this,(v,h,m)->{date.set(java.util.Calendar.HOUR_OF_DAY,h);date.set(java.util.Calendar.MINUTE,m);paint.run();},date.get(java.util.Calendar.HOUR_OF_DAY),date.get(java.util.Calendar.MINUTE),true).show());
        EditText notes=contactField("Notas de la conversación",value(item,"transcript"),10000,true,InputType.TYPE_CLASS_TEXT);
        body.addView(text("Hora de Bolivia. Este borrador no se confirma ni se envía a inteligencia artificial.",13,MUTED,false));gap(body,14);
        action("Guardar borrador",true,()->{
            try{
                JSONObject data=new JSONObject();
                if(!edit||dateChanged[0])data.put("date",fmt.format(date.getTime()));
                if(!edit||!notes.getText().toString().equals(value(item,"transcript")))data.put("transcript",notes.getText().toString());
                if(edit&&data.length()==0){status.setText("No hay cambios por guardar.");return;}
                if(edit)task("Guardando visita…",()->api.editVisit(id,revision,data),saved->detail("visits",saved.getJSONObject("item"),cursor));
                else{
                    data.put("clientId",client.getString("id")).put("propertyId",property.getString("id"));
                    pendingVisit=data;pendingVisitKey=java.util.UUID.randomUUID().toString();submitVisit(cursor);
                }
            }catch(JSONException e){error("Revisá los datos de la visita.");}
        });
        if(edit)action("Recargar versión del servidor",false,()->new AlertDialog.Builder(this).setTitle("Recargar visita")
            .setMessage("Se descartarán las notas que no guardaste.").setNegativeButton("Cancelar",null)
            .setPositiveButton("Recargar",(d,w)->openVisit(id,cursor)).show());
        action("Volver a visitas",false,()->load(cursor));
    }
    private void submitVisit(String cursor){
        if(pendingVisit==null||pendingVisitKey.isEmpty())return;
        final JSONObject data=pendingVisit;final String key=pendingVisitKey;
        frame("Guardando visita","Se conserva la referencia hasta confirmar la respuesta.",true);
        action("Reintentar registro",true,()->submitVisit(cursor));
        action("Volver a visitas",false,()->load(cursor));
        task("Guardando borrador…",()->api.createVisit(data,key),saved->{
            pendingVisit=null;pendingVisitKey="";
            detail("visits",saved.getJSONObject("item"),cursor);
        });
    }
    private void beginCommercial(String kind,String cursor){
        if(commercialPending.containsKey(kind)){
            frame("Registro pendiente","Reintentá la misma solicitud para evitar duplicados.",true);
            action("Reintentar registro",true,()->submitCommercial(kind,cursor));
            action("Volver",false,()->load(cursor));
            action("Descartar referencia",false,()->new AlertDialog.Builder(this).setTitle("Descartar referencia")
                .setMessage("El registro podría estar guardado. Consultá la cartera antes de repetirlo.")
                .setNegativeButton("Conservar",null).setPositiveButton("Descartar",(d,w)->{commercialPending.remove(kind);commercialKeys.remove(kind);load("");}).show());
            return;
        }
        if(kind.equals("events")){
            frame("Agendar actividad","Elegí si querés vincularla con tu cartera.",true);
            action("Actividad personal",true,()->commercialForm(kind,null,null,null,cursor));
            action("Vincular cliente o inmueble",false,()->pickCommercial(kind,"clients","",cursor,null));
            action("Volver",false,()->load(cursor));
        }else pickCommercial(kind,"clients","",cursor,null);
    }
    private void pickCommercial(String kind,String link,String after,String cursor,JSONObject client){
        boolean customer=link.equals("clients"),optional=kind.equals("events");
        frame(customer?"Elegir cliente":"Elegir inmueble","Cartera asignada",true);
        action("Cancelar",false,()->load(cursor));
        task("Consultando cartera…",()->api.page(link,after),result->{
            frame(customer?"Elegir cliente":"Elegir inmueble","Cartera asignada",true);
            if(optional)action(customer?"Sin cliente":"Sin inmueble",false,()->{
                if(customer)pickCommercial(kind,"properties","",cursor,null);
                else commercialForm(kind,null,client,null,cursor);
            });
            JSONArray items=result.getJSONArray("items");
            if(items.length()==0)body.addView(text("No hay registros asignados en esta página.",14,MUTED,false));
            for(int i=0;i<items.length();i++){
                JSONObject item=items.getJSONObject(i);
                LinearLayout row=column();row.setPadding(0,dp(14),0,dp(14));
                row.addView(text(title(link,item),16,INK,true));row.addView(text(subtitle(link,item),13,MUTED,false));
                row.setFocusable(true);row.setClickable(true);
                row.setOnClickListener(v->{if(!busy){if(customer)pickCommercial(kind,"properties","",cursor,item);else commercialForm(kind,null,client,item,cursor);}});
                body.addView(row);rule();
            }
            if(!result.isNull("nextCursor"))action("Ver más",true,()->pickCommercial(kind,link,result.optString("nextCursor"),cursor,client));
            if(!after.isEmpty())action("Primera página",false,()->pickCommercial(kind,link,"",cursor,client));
            action("Cancelar",false,()->load(cursor));
        });
    }
    private void openCommercial(String kind,String id,String cursor){
        task("Consultando expediente…",()->api.commercial(kind,id),result->commercialForm(kind,result,null,null,cursor));
    }
    private Spinner commercialChoice(String label,String[] options,String current){
        Spinner picker=choose(label,options);
        picker.setSelection(Math.max(0,java.util.Arrays.asList(options).indexOf(current)));
        return picker;
    }
    private void commercialForm(String kind,JSONObject envelope,JSONObject client,JSONObject property,String cursor){
        boolean edit=envelope!=null,event=kind.equals("events");
        JSONObject record=edit?envelope.optJSONObject("item"):new JSONObject();
        if(record==null){error(null);return;}
        String id=record.optString("id");long revision=edit?envelope.optLong("revision",0):0;
        frame(event?(edit?"Editar actividad":"Agendar actividad"):(edit?"Editar oportunidad":"Nueva oportunidad"),
            edit?"Los vínculos y la asignación no se modifican.":(client==null?"Sin cliente":client.optString("name"))+" · "+(property==null?"Sin inmueble":property.optString("title")),true);
        String[] types={"Visita","Seguimiento","Llamada","Documentación","Otro"},statuses={"Pendiente","Completada","Cancelada"};
        String[] stages={"Contacto","Visita","Oferta","Negociación","Cierre","Descartada"},currencies={"USD","BOB"};
        String firstKey=event?"type":"stage",secondKey=event?"status":"currency";
        String[] firstOptions=event?types:stages,secondOptions=event?statuses:currencies;
        if(edit&&(!java.util.Arrays.asList(firstOptions).contains(value(record,firstKey))||
            !java.util.Arrays.asList(secondOptions).contains(value(record,secondKey)))){
            error("El registro tiene valores anteriores incompatibles. Consultá a gerencia.");
            action("Volver",false,()->load(cursor));return;
        }
        EditText titleField=event?contactField("Actividad",value(record,"title"),2000,false,InputType.TYPE_CLASS_TEXT):null;
        Spinner first=commercialChoice(event?"Tipo":"Etapa comercial",firstOptions,value(record,firstKey));
        Spinner second=commercialChoice(event?"Estado":"Moneda",secondOptions,value(record,secondKey));
        EditText amount=event?null:contactField("Valor de la operación",value(record,"value"),25,false,InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_DECIMAL);
        java.util.TimeZone tz=java.util.TimeZone.getTimeZone("America/La_Paz");
        java.text.SimpleDateFormat fmt=new java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm",java.util.Locale.US);
        fmt.setTimeZone(tz);fmt.setLenient(false);
        java.util.Calendar date=java.util.Calendar.getInstance(tz);
        boolean[] dateChanged={false};
        if(event){
            if(edit){
                String old=value(record,"date");
                try{if(old.length()<16)throw new java.text.ParseException("Fecha",0);date.setTime(fmt.parse(old.substring(0,16)));}
                catch(Exception e){error("Fecha existente incompatible. Consultá a gerencia.");action("Volver",false,()->load(cursor));return;}
            }
            TextView shown=text(fmt.format(date.getTime()).replace("T"," · ")+" · Bolivia",17,INK,true);body.addView(shown);
            Runnable paint=()->{dateChanged[0]=true;shown.setText(fmt.format(date.getTime()).replace("T"," · ")+" · Bolivia");};
            action("Elegir fecha",false,()->new android.app.DatePickerDialog(this,(v,y,m,d)->{date.set(y,m,d);paint.run();},date.get(java.util.Calendar.YEAR),date.get(java.util.Calendar.MONTH),date.get(java.util.Calendar.DAY_OF_MONTH)).show());
            action("Elegir hora",false,()->new android.app.TimePickerDialog(this,(v,h,m)->{date.set(java.util.Calendar.HOUR_OF_DAY,h);date.set(java.util.Calendar.MINUTE,m);paint.run();},date.get(java.util.Calendar.HOUR_OF_DAY),date.get(java.util.Calendar.MINUTE),true).show());
        }
        EditText notes=contactField("Notas y próximo paso",value(record,"notes"),4000,true,InputType.TYPE_CLASS_TEXT);
        action("Guardar",true,()->{
            try{
                JSONObject data=new JSONObject();
                String v1=firstOptions[first.getSelectedItemPosition()],v2=secondOptions[second.getSelectedItemPosition()];
                String note=notes.getText().toString();
                if(!edit||!v1.equals(value(record,firstKey)))data.put(firstKey,v1);
                if(!edit||!v2.equals(value(record,secondKey)))data.put(secondKey,v2);
                if(!edit||!note.equals(value(record,"notes")))data.put("notes",note);
                if(event){
                    String heading=titleField.getText().toString().trim();
                    if(heading.isEmpty()){error("Completá el título de la actividad.");return;}
                    if(!edit||!heading.equals(value(record,"title")))data.put("title",heading);
                    if(!edit||dateChanged[0])data.put("date",fmt.format(date.getTime()));
                }else{
                    String raw=amount.getText().toString().trim();
                    if(!edit||!raw.equals(value(record,"value"))){
                        if(raw.isEmpty())data.put("value",JSONObject.NULL);
                        else{double number=Double.parseDouble(raw);if(!Double.isFinite(number)||number<0||number>1e12){error("Revisá el importe.");return;}data.put("value",number);}
                    }
                }
                if(edit&&data.length()==0){status.setText("No hay cambios por guardar.");return;}
                if(!edit){
                    if(client!=null)data.put("clientId",client.getString("id"));
                    if(property!=null)data.put("propertyId",property.getString("id"));
                }
                Runnable save=()->{
                    if(edit)task("Guardando…",()->api.editCommercial(kind,id,revision,data),saved->detail(kind,saved.getJSONObject("item"),cursor));
                    else{commercialPending.put(kind,data);commercialKeys.put(kind,java.util.UUID.randomUUID().toString());submitCommercial(kind,cursor);}
                };
                if(!event&&(v1.equals("Cierre")||v1.equals("Descartada"))&&(!edit||!v1.equals(value(record,"stage"))))
                    new AlertDialog.Builder(this).setTitle("Confirmar etapa").setMessage("Se registrará "+v1+". No cambia la disponibilidad del inmueble ni genera una factura.")
                        .setNegativeButton("Revisar",null).setPositiveButton("Confirmar",(d,w)->save.run()).show();
                else save.run();
            }catch(JSONException|NumberFormatException e){error("Revisá los datos antes de guardar.");}
        });
        if(edit)action("Recargar versión del servidor",false,()->new AlertDialog.Builder(this).setTitle("Recargar expediente")
            .setMessage("Se descartarán los cambios que no guardaste.").setNegativeButton("Cancelar",null)
            .setPositiveButton("Recargar",(d,w)->openCommercial(kind,id,cursor)).show());
        action("Volver",false,()->load(cursor));
    }
    private void submitCommercial(String kind,String cursor){
        JSONObject data=commercialPending.get(kind);String key=commercialKeys.get(kind);
        if(data==null||key==null)return;
        frame("Guardando registro","Se conserva la referencia hasta confirmar la respuesta.",true);
        action("Reintentar registro",true,()->submitCommercial(kind,cursor));action("Volver",false,()->load(cursor));
        task("Guardando…",()->api.createCommercial(kind,data,key),saved->{
            commercialPending.remove(kind);commercialKeys.remove(kind);detail(kind,saved.getJSONObject("item"),cursor);
        });
    }
    private String owner(){
        return profile==null?"":profile.optString("workspaceId")+"/"+profile.optString("id");
    }
    private void documents(String record,String after,String cursor,boolean writable){
        frame("Documentos y fotografías","Archivos verificados del expediente",true);
        action("Volver a la cartera",false,()->load(cursor));
        task("Consultando adjuntos…",()->api.documents(record,after),r->{
            frame("Documentos y fotografías","Archivos verificados del expediente",true);
            if(writable){
                if(pendingDocument!=null&&record.equals(pendingDocument.record)&&owner().equals(pendingDocument.owner)){
                    body.addView(text("Pendiente: "+pendingDocument.filename,15,INK,true));
                    action("Enviar o reintentar adjunto",true,()->sendDocument(cursor));
                    action("Descartar selección",false,()->new AlertDialog.Builder(this).setTitle("Descartar referencia")
                        .setMessage("El archivo podría estar guardado. Revisá el listado antes de volver a adjuntarlo.")
                        .setNegativeButton("Conservar",null).setPositiveButton("Descartar",(d,w)->{pendingDocument=null;documents(record,"",cursor,true);}).show());
                }else if(pendingDocument==null)action("Adjuntar foto o PDF",true,()->chooseDocument(record));
                else body.addView(text("Hay un adjunto pendiente en otro expediente. Revisalo desde Clientes.",13,MUTED,false));
            }
            JSONArray items=r.getJSONArray("items");
            if(items.length()==0)body.addView(text("Sin archivos verificados en esta página.",14,MUTED,false));
            for(int i=0;i<items.length();i++){
                JSONObject f=items.getJSONObject(i);
                body.addView(text(f.optString("filename"),16,INK,true));
                body.addView(text(f.optString("mime")+" · Verificado",13,MUTED,false));gap(body,12);rule();
            }
            if(!r.isNull("nextCursor"))action("Ver más archivos",true,()->documents(record,r.optString("nextCursor"),cursor,writable));
            if(!after.isEmpty())action("Primera página",false,()->documents(record,"",cursor,writable));
            action("Actualizar",false,()->documents(record,after,cursor,writable));
            action("Volver a la cartera",false,()->load(cursor));
        });
    }
    private void chooseDocument(String record){
        if(profile==null||pendingDocument!=null||!CoreV2Api.validId(record))return;
        pickingRecord=record;pickingOwner=owner();
        android.content.Intent intent=new android.content.Intent(android.content.Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(android.content.Intent.CATEGORY_OPENABLE);intent.setType("*/*");
        intent.putExtra(android.content.Intent.EXTRA_MIME_TYPES,new String[]{"application/pdf","image/jpeg","image/png","image/webp"});
        intent.addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try{startActivityForResult(intent,PICK_DOCUMENT);}catch(Exception e){pickingRecord="";pickingOwner="";error("No se pudo abrir el selector.");}
    }
    @Override protected void onActivityResult(int code,int result,android.content.Intent data){
        super.onActivityResult(code,result,data);
        if(code!=PICK_DOCUMENT)return;
        String record=pickingRecord,expected=pickingOwner;pickingRecord="";pickingOwner="";
        if(result!=RESULT_OK||data==null||data.getData()==null||profile==null||!owner().equals(expected)||!CoreV2Api.validId(record)||pendingDocument!=null)return;
        android.net.Uri uri=data.getData();
        if(!"content".equals(uri.getScheme())){error("Seleccioná un archivo desde Android.");return;}
        String mime=getContentResolver().getType(uri);
        if(!CoreV2Api.documentMime(mime)){error("Formato no admitido.");return;}
        // Generated name avoids unsafe or misleading provider-supplied paths.
        String ext="application/pdf".equals(mime)?".pdf":"image/jpeg".equals(mime)?".jpg":"image/png".equals(mime)?".png":".webp";
        String filename="adjunto-"+java.util.UUID.randomUUID().toString()+ext;
        pendingDocument=new PendingDocument(record,expected,uri,mime,filename);
        // onStart may refresh the list after returning from Android's picker;
        // the pending reference remains available in Clientes.
        if(foreground&&!busy&&!recheck)documents(record,"","",true);
    }
    private void sendDocument(String cursor){
        PendingDocument pending=pendingDocument;
        if(pending==null||!owner().equals(pending.owner))return;
        new AlertDialog.Builder(this).setTitle("Enviar archivo privado")
            .setMessage("Confirmá que tenés autorización para incorporar el archivo al expediente y compartirlo con gerencia.")
            .setNegativeButton("Cancelar",null).setPositiveButton("Enviar",(d,w)->{
                task("Verificando y enviando archivo…",()->{
                    if(pending.bytes==null){
                        java.io.ByteArrayOutputStream out=new java.io.ByteArrayOutputStream();
                        try(java.io.InputStream input=getContentResolver().openInputStream(pending.uri)){
                            if(input==null)throw new java.io.IOException("Archivo no disponible");
                            byte[] buffer=new byte[16384];int n;
                            while((n=input.read(buffer))!=-1){
                                if(out.size()+n>CoreV2Api.MAX_DOCUMENT)throw new CoreV2Api.Failure(400,"El archivo supera 10 MiB.");
                                out.write(buffer,0,n);
                            }
                        }
                        if(out.size()==0)throw new CoreV2Api.Failure(400,"El archivo está vacío.");
                        pending.bytes=out.toByteArray();
                    }
                    return api.uploadDocument(pending.record,pending.filename,pending.mime,pending.bytes,pending.key);
                },saved->{pendingDocument=null;documents(pending.record,"",cursor,true);});
            }).show();
    }
    private void logout(){
        if(busy)return;
        if(pendingCreate!=null||pendingVisit!=null||!commercialPending.isEmpty()||pendingDocument!=null){new AlertDialog.Builder(this).setTitle("Registro sin confirmar")
            .setMessage("Si cerrás sesión perderás las referencias de reintento. Los registros podrían estar guardados. Revisá la cartera y las visitas antes de repetirlos.")
            .setNegativeButton("Conservar sesión",null).setPositiveButton("Cerrar sesión",(d,w)->{pendingCreate=null;pendingKey="";pendingVisit=null;pendingVisitKey="";commercialPending.clear();commercialKeys.clear();pendingDocument=null;logout();}).show();return;}
        // Hide information immediately. A network failure cannot keep data visible.
        profile=null;recheck=false;frame("Cerrando sesión","Eliminando el acceso local.",false);
        busy=true;
        worker.execute(()->{
            boolean ok=true;try{api.logout();}catch(Exception e){ok=false;}
            final boolean revoked=ok;
            ui.post(()->{if(destroyed)return;busy=false;login();if(!revoked)status.setText("Acceso local cerrado. No se pudo confirmar la revocación en el servidor.");});
        });
    }
    @Override protected void onStart(){super.onStart();foreground=true;if(recheck&&profile!=null&&!busy){recheck=false;load("");}}
    @Override protected void onStop(){
        foreground=false;recheck=profile!=null;
        if(profile!=null){frame("Nexo Agente","Verificando acceso al volver.",false);}
        super.onStop();
    }
    @Override public void onBackPressed(){if(busy)return;if(profile!=null)load("");else super.onBackPressed();}
    @Override protected void onDestroy(){destroyed=true;worker.shutdownNow();super.onDestroy();}
}
