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
        profile=null;recheck=false;
        frame("Tu cartera","Laboratorio de consultas. Solo lectura; no se envían cambios al CRM.",false);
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
        row.setOnClickListener(v->{if(!busy)detail(kind,record,cursor);});
        body.addView(row,new LinearLayout.LayoutParams(-1,-2));rule();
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
        action("Volver a la cartera",false,()->load(cursor));
        action("Cerrar sesión",false,this::logout);
    }
    private void logout(){
        if(busy)return;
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
