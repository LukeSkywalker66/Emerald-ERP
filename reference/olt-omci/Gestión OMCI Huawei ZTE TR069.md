# **Análisis Exhaustivo de Interoperabilidad OMCI para la Provisión de TR-069 en Redes GPON Multi-Fabricante (ZTE y Huawei)**

La masificación de las redes de fibra óptica hasta el hogar (FTTH) basadas en el estándar GPON ha impulsado a los proveedores de servicios de Internet (ISP) a desplegar infraestructuras heterogéneas. En el núcleo de estas redes, predominan las OLT de fabricantes como Huawei y ZTE. Sin embargo, en el extremo del cliente, la diversidad de Terminales de Red Óptica (ONT) abarca una multitud de marcas (Fiberhome, VSOL, C-Data, Nokia, etc.). Esta realidad operativa choca frontalmente con las barreras de interoperabilidad impuestas por los fabricantes de OLTs.  
El desafío técnico primordial presenta una situación del "huevo y la gallina": para que un servidor de autoconfiguración (ACS) bajo el protocolo TR-069 pueda gestionar y provisionar los servicios finales del cliente (como la WAN de Internet PPPoE o el Wi-Fi), el ACS necesita poder comunicarse con la ONT a través de una red IP. Por lo tanto, es absolutamente mandatorio que la OLT logre crear, mediante el protocolo OMCI, una primera conexión de red sana: la **WAN de Gestión TR-069**. Si esta interfaz inicial no se levanta correctamente, o si el intento de crearla corrompe la memoria de la ONT dejándola inoperativa, todo el proceso de aprovisionamiento falla.  
Recientemente, plataformas de gestión de red de terceros como SmartOLT han demostrado empíricamente que existe una metodología operativa para sortear estas barreras en casi todos los fabricantes, logrando crear esta WAN de gestión de manera universal y aséptica. Este documento disecciona y revela la ingeniería detrás de este hito, detallando las configuraciones precisas en los entornos de Huawei y ZTE.

## **Fundamentos Arquitectónicos: El Protocolo OMCI y la Base de Información de Gestión (MIB)**

Para comprender la raíz de la corrupción de las interfaces WAN, es imperativo analizar la arquitectura del estándar OMCI, definido por la recomendación ITU-T G.9881. Toda la configuración se abstrae en un modelo orientado a objetos conocido como la Base de Información de Gestión (MIB).  
Cada componente de la ONT está representado por una Entidad Administrada (ME). El estándar clasifica estas entidades en dos categorías2:

> 1. **OMCI Base:** MEs estandarizadas universalmente. Cualquier ONT comprende e implementa estas MEs sin errores.  
> 2. **OMCI Extendido:** MEs propietarias para funciones avanzadas como la orquestación de interfaces WAN residenciales (Home Gateway)3.

Cuando un administrador (o un sistema de gestión no optimizado) intenta crear la WAN de gestión en una ONT de terceros utilizando los métodos por defecto de una OLT (especialmente Huawei), la OLT transmite una secuencia de MEs extendidas propietarias o configuraciones basadas en XML. La ONT receptora mapea los valores incorrectamente en su MIB interna, generando interfaces WAN corruptas que consumen recursos del sistema, bloquean la conexión TR-069, o provocan ciclos de reinicio infinitos (boot loops) en el equipo7.

## **La Solución Estructural: Construcción Segura de la WAN de Gestión TR-069**

El éxito de plataformas como SmartOLT para superar la barrera de los fabricantes no reside en evitar la creación de la WAN mediante OMCI, sino en **forzar a la OLT a utilizar estrictamente el OMCI Base** para construir exclusivamente la puerta de acceso (la WAN de gestión TR-069).  
El paradigma funcional se basa en los siguientes pasos ineludibles:

> 1. Preparar la OLT para que abandone sus métodos de orquestación propietarios y se ciña al estándar OMCI puro para la configuración del Home Gateway.  
> 2. Levantar una interfaz IP (IP-Host o VEIP) saneada, asignándole la VLAN de gestión del ISP.  
> 3. Inyectar las credenciales y la URL del servidor ACS (TR-069) sin tocar ningún parámetro de la conexión a Internet del usuario.

Una vez que la ONT establece esta conexión básica y contacta al servidor ACS a través de la WAN de gestión recién creada, es el protocolo TR-069 el encargado de aprovisionar la interfaz WAN para el servicio de Internet del cliente y configurar las redes inalámbricas7. Al delegar la Capa 3 del usuario final al TR-069, la interoperabilidad está garantizada11.

## **Ingeniería de Tolerancia e Inyección OMCI en OLTs Huawei**

Los equipos Huawei (series MA5600T, MA5800) intentan por defecto orquestar la configuración de las pasarelas residenciales (Home Gateways) utilizando flujos de trabajo propietarios (XML). Para lograr que la WAN de gestión se cree de forma saludable en ONTs de terceros, es obligatorio alterar este comportamiento a nivel global.

### **El Hito del Aprovisionamiento: config-method omci**

El "secreto" estructural para evitar la corrupción de ONTs de terceros en Huawei reside en un único parámetro global. Mediante la CLI, es necesario forzar a la OLT a que utilice el protocolo OMCI puro para configurar el Home Gateway en lugar de sus métodos por defecto12. Esto se logra ejecutando el siguiente comando en el modo de configuración global: gpon ont home-gateway config-method omci12.  
Al aplicar este comando, cuando la OLT envíe las instrucciones de red (VLAN, IP, etc.) para crear la WAN de gestión TR-069, lo hará utilizando secuencias estándar universales (OMCI Base), eliminando la causa raíz de la corrupción de la NVRAM en equipos de otros fabricantes13.

### **Relajación de Seguridad (Firmwares V20+)**

Un desafío contemporáneo en ecosistemas Huawei radica en la evolución de su firmware. En las versiones V100R020 o superiores, si una ONT de terceros responde con protocolos o MEs privadas desconocidas durante la negociación OMCI, la OLT descarta el mensaje por motivos de seguridad y marca la ONT como "Failed"7. Para mitigar esto, se debe mapear el Vendor ID de la ONT de terceros bajo reglas de interoperabilidad menos estrictas (ITU-T G.984): xpon ont-interoperability-mode gpon vendor \[ID\_DEL\_VENDOR\] itu-t g98415.

### **Ejecución de Comandos para la WAN TR-069 (Huawei)**

Con el entorno global sanitizado, la herramienta de gestión define el perfil del ACS y luego instruye a la OLT a crear la WAN de gestión mediante los comandos estándar:

> 1. **Creación del Perfil TR-069 Global:** ont tr069-server-profile add profile-id 1 profile-name "ACS-Profile" url "http\://acs.isp.com:7547" user "admin" "password" auth-realm "auth"16.  
> 2. **Aplicación a la ONT (Creación de la Puerta de Acceso):** Se utiliza el comando de inyección de configuración sobre el puerto PON y el ID de la ONT correspondiente para forzar la creación de la interfaz: ont tr069-server-config pon 0 all profile-id 116.

A partir de aquí, la ONT asimila la configuración estándar, levanta la VLAN de gestión a través del IP-Host, obtiene una IP por DHCP de la red interna del ISP y contacta al ACS.

## **Ingeniería de Tolerancia e Inyección OMCI en OLTs ZTE**

Las OLTs ZTE (C300, C320, C600) presentan una tolerancia nativa mucho mayor hacia MIBs de terceros, operando de manera más apegada al estándar OMCI por defecto. Sin embargo, su modelo requiere configuraciones explícitas de etiquetado de VLAN y políticas de cortafuegos (Security Management) directamente inyectadas vía OMCI para que la WAN de gestión pueda cursar tráfico.

### **Construcción de la WAN de Gestión en ZTE**

Para crear la conexión TR-069 en ZTE, la gestión se realiza en el contexto del puerto de la ONU (pon-onu-mng). La secuencia exacta para construir la WAN de gestión de forma exitosa en marcas de terceros involucra:

> 1. **Desbloqueo e Inyección del ACS:** Se debe revocar cualquier restricción de fábrica y apuntar la interfaz hacia el servidor. tr069-mgmt 1 state unlock tr069-mgmt 1 acs \[URL\_ACS\] validate basic username admin password \[PASS\]16.  
> 2. **Etiquetado de la WAN de Gestión:** Este es el paso crítico donde se instancia la Capa 2 de la WAN. Se le asigna la prioridad y la VLAN correspondiente a la red de gestión del ISP. tr069-mgmt 1 tag pri 5 vlan \[VLAN\_GESTION\]16.  
> 3. **Reglas de Seguridad de Ingreso (Firewall Interno):** Incluso si la WAN se crea de forma sana, el tráfico hacia la OLT será descartado si no se habilitan las políticas internas. El script debe declarar reglas explícitas que permitan el tráfico con tipo de ingreso LAN hacia el protocolo TR-069. security-mgmt 99 state enable ingress-type lan protocol tr06916. (Nota: En la serie C6XX se utilizan índices numéricos de dos dígitos como el 99, mientras que arquitecturas más antiguas permitían usar el 99916).

## **Orquestación Avanzada y Servidores ACS**

La infraestructura de red subyacente es crítica para el éxito de esta puerta de acceso. Plataformas como SmartOLT utilizan topologías avanzadas para asegurar que las ONTs se comuniquen con el ACS sin experimentar problemas de enrutamiento8.  
Se debe crear una VLAN dedicada al tráfico de gestión, etiquetada desde el puerto Uplink de la OLT hasta el router de borde (MikroTik), el cual funcionará como puerta de enlace y servidor DHCP8. El aspecto topológico más crítico es **evitar la Traducción de Direcciones de Red (NAT)** entre el servidor ACS y la VLAN de gestión. Si el ACS visualiza todas las ONTs provenientes de una única IP "nateada", los procesos de Invocación de Conexión (Connection Request) fracasarán9.  
Una vez que la WAN de gestión es creada exitosamente vía OMCI sin corromper la ONT, el dispositivo obtiene su IP y envía un mensaje HTTP POST (Inform) al ACS. Al recibir este mensaje, la plataforma toma el control absoluto del equipo a través de llamadas a Procedimiento Remoto (RPC), provisionando finalmente el servicio PPPoE del usuario, los SSIDs de Wi-Fi y confirmando el éxito del aprovisionamiento multi-vendor.

## **Estrategias de Mitigación de Último Recurso: Fallback DHCP Opción 43**

Si alguna ONT particular posee un firmware tan limitado que rechaza la creación de la WAN mediante las MEs de TR-069, se puede utilizar la Opción 43 del protocolo DHCP como plan de contingencia18. En este escenario, la OLT solo se limita a levantar una interfaz IP básica en la VLAN de gestión, y el servidor DHCP del ISP (MikroTik) inyecta la URL y credenciales del ACS directamente en la concesión de la IP (DHCP Lease), forzando a la ONT a reportarse al sistema de gestión10.

#### **Obras citadas**

> 1. ITU-T G.988 OMCI Specification \| PDF \| Computer Network \- Scribd, [https\://www\.scribd.com/document/629187512/T-REC-G-988-201010-S-PDF-E](https://www.scribd.com/document/629187512/T-REC-G-988-201010-S-PDF-E)  
> 2. T Rec G.988 201711 I\!\!pdf e PDF \- Scribd, [https\://www\.scribd.com/document/443301074/T-REC-G-988-201711-I-PDF-E-pdf](https://www.scribd.com/document/443301074/T-REC-G-988-201711-I-PDF-E-pdf)  
> 3. OMCI Specification Overview \- ITU-T G.988 \| PDF \- Scribd, [https\://www\.scribd.com/document/478731095/T-REC-G-988-201210-I-PDF-E](https://www.scribd.com/document/478731095/T-REC-G-988-201210-I-PDF-E)  
> 4. Shahed Israr \| GPON Network Engineer and Huawei GPON Specialist, [https\://gponsolution.com/author/shahed/page/3](https://gponsolution.com/author/shahed/page/3)  
> 5. huawei olt configuration step by step \- Je Technologie, [https\://jetechnologie.com/james9ed4/aquaf56a/rendering84b1/668766765bcd0ac7848eade8](https://jetechnologie.com/james9ed4/aquaf56a/rendering84b1/668766765bcd0ac7848eade8)  
> 6. Open OMCI Specification Edition 3.0 Abstract, [https\://wiki-archive.opencord.org/attachments/1966449/2557137.pdf](https://wiki-archive.opencord.org/attachments/1966449/2557137.pdf)  
> 7. SmartOLT — OLT management software for ISPs, [https\://www\.smartolt.com/](https://www.smartolt.com/)  
> 8. VPN Tunnel and TR069 configuration \- SmartOLT, [https\://www\.smartolt.com/setup\_instructions\_tr069.html](https://www.smartolt.com/setup_instructions_tr069.html)  
> 9. 2.1 Configure TR-069 \- SmartOLT User Manual, [https\://howto.smartolt.com/tr069-setup.html](https://howto.smartolt.com/tr069-setup.html)  
> 10. Video VPN \&TR069 \- SmartOLT, [https\://smartolt.ws/video-vpn-tr069/](https://smartolt.ws/video-vpn-tr069/)  
> 11. What Is TR-069? The ACS Protocol Explained \- Corbrain, [https\://corbrain.ai/en/tr-069.html](https://corbrain.ai/en/tr-069.html)  
> 12. How to automate customer provisioning process\! \- Made4it, [https\://made4it.com.br/en/blog/how-to-automate-customer-provisioning-process/](https://made4it.com.br/en/blog/how-to-automate-customer-provisioning-process/)  
> 13. Configuring ONT WAN Interfaces on OLT \| PDF \| Ip Address \- Scribd, [https\://es.scribd.com/document/515430763/HUAWEI-OMCI-WAN-Configuration](https://es.scribd.com/document/515430763/HUAWEI-OMCI-WAN-Configuration)  
> 14. SmartAX MA5800-X2 Cannot ping the ONT \- Thunder-link.com, [https\://www\.thunder-link.com/blog/smartax-ma5800-x2-cannot-ping-the-ont/](https://www.thunder-link.com/blog/smartax-ma5800-x2-cannot-ping-the-ont/)  
> 15. Why 3rd-Party ONUs is in config status failed after OLT upgraded?, [https\://www\.thunder-link.com/blog/why-3rd-party-onus-is-in-config-status-failed-after-olt-upgraded/](https://www.thunder-link.com/blog/why-3rd-party-onus-is-in-config-status-failed-after-olt-upgraded/)  
> 16. TR-069 por OMCI na OLT \| RC ACS Docs, [https\://rcacs.com.br/docs/tr069-por-omci-olt](https://rcacs.com.br/docs/tr069-por-omci-olt)  
> 17. Ativação tr-069 Por Olts Via Omci \| PDF \- Scribd, [https\://es.scribd.com/document/763563576/ativacao-tr-069-por-olts-via-omci](https://es.scribd.com/document/763563576/ativacao-tr-069-por-olts-via-omci)  
> 18. Novedades y actualizaciones del software \| ColombiaWISP, [https\://colombiawisp.com/novedades](https://colombiawisp.com/novedades)  
> 19. TR-069 \- HALNy NETWORKS, [https\://halny.com/knowledge-base/tr-069/](https://halny.com/knowledge-base/tr-069/)