import React, { useState, useEffect, useRef } from 'react';
import {
  StyleSheet, Text, View, TextInput, TouchableOpacity, FlatList,
  SafeAreaView, StatusBar, ActivityIndicator, Alert, Modal, Platform,
  KeyboardAvoidingView, ScrollView, Keyboard, Image, Linking
} from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { CameraView, useCameraPermissions } from 'expo-camera';
import io from 'socket.io-client';

export default function App() {
  const [paired, setPaired] = useState(false);
  const [serverUrl, setServerUrl] = useState('');
  const [token, setToken] = useState('');
  const [pcName, setPcName] = useState('Tilux-PC');
  const [statusText, setStatusText] = useState('Disconnected');
  const [prompt, setPrompt] = useState('');
  const [messages, setMessages] = useState([]);
  const [loading, setLoading] = useState(false);
  const [streamingReply, setStreamingReply] = useState('');
  const [statusDetail, setStatusDetail] = useState('Tilux is processing on PC...');
  const [sessionId, setSessionId] = useState(null);
  const [plan, setPlan] = useState([]);
  const [subEvents, setSubEvents] = useState([]);
  const [showScanner, setShowScanner] = useState(false);

  const socketRef = useRef(null);
  const scanLock = useRef(false);
  const listRef = useRef(null);
  const sessionIdRef = useRef(null);
  const tokenRef = useRef('');
  const serverUrlRef = useRef('');
  const hostIdRef = useRef('');
  const [permission, requestPermission] = useCameraPermissions();

  useEffect(() => {
    loadSavedConnection();
  }, []);

  const resolveHostFromFirebase = async (hostId) => {
    const cleanId = (hostId || '').trim();
    if (!cleanId) return null;
    try {
      const resp = await fetch(`https://tiluxasm-default-rtdb.firebaseio.com/hosts/${encodeURIComponent(cleanId)}.json`);
      if (!resp.ok) return null;
      const hData = await resp.json();
      if (!hData || typeof hData !== 'object') return null;
      return {
        url: hData.tunnel_url || hData.local_url || '',
        localUrl: hData.local_url || '',
        pcName: hData.pc_name || ''
      };
    } catch (_) {
      return null;
    }
  };

  const loadSavedConnection = async () => {
    try {
      const savedUrl = await AsyncStorage.getItem('tilux_url');
      const savedToken = await AsyncStorage.getItem('tilux_token');
      const savedHostId = await AsyncStorage.getItem('tilux_host_id');
      if (savedHostId) hostIdRef.current = savedHostId;

      if (savedToken && (savedUrl || savedHostId)) {
        setToken(savedToken);
        tokenRef.current = savedToken;
        let resolvedUrl = savedUrl || '';
        if (savedHostId) {
          const fresh = await resolveHostFromFirebase(savedHostId);
          if (fresh && fresh.url) resolvedUrl = fresh.url;
          if (fresh && fresh.pcName) setPcName(fresh.pcName);
        }
        if (resolvedUrl) {
          setServerUrl(resolvedUrl);
          connectSocket(resolvedUrl, savedToken, savedHostId || '');
        }
      }
    } catch (e) {
      console.log('Failed to load connection', e);
    }
  };

  const normalizeUrl = (rawUrl) => {
    let clean = (rawUrl || '').trim();
    if (!clean) return '';
    let isHttps = clean.toLowerCase().startsWith('https://') || clean.toLowerCase().startsWith('wss://') || clean.includes('trycloudflare') || clean.includes('ngrok');
    clean = clean.replace(/^(wss?:\/\/|https?:\/\/)/i, '');
    clean = clean.replace(/\/+$/, '');
    if (!clean.includes(':') && !clean.includes('ngrok') && !clean.includes('cloudflare') && !clean.includes('trycloudflare') && !clean.includes('vercel') && !clean.includes('firebase')) {
      clean = clean + ':8932';
    }
    return (isHttps ? 'https://' : 'http://') + clean;
  };

  const connectSocket = (url, connToken, explicitHostId = '') => {
    if (socketRef.current) {
      try {
        socketRef.current.removeAllListeners();
        socketRef.current.disconnect();
      } catch (_) {}
    }

    const targetUrl = normalizeUrl(url);
    setServerUrl(targetUrl);
    serverUrlRef.current = targetUrl;
    tokenRef.current = connToken;
    if (explicitHostId) hostIdRef.current = explicitHostId;

    const socket = io(targetUrl, {
      transports: ['polling', 'websocket'],
      reconnection: true,
      reconnectionAttempts: Infinity,
      reconnectionDelay: 1000,
      reconnectionDelayMax: 4000,
      timeout: 12000
    });
    socketRef.current = socket;

    let errCount = 0;
    socket.on('connect', () => {
      errCount = 0;
      setStatusText('Connecting...');
      socket.emit('pair_device', { token: connToken });
    });
    socket.on('connect_error', async () => {
      errCount++;
      setStatusText('Reconnecting...');
      if (errCount % 3 === 2 && hostIdRef.current) {
        const fresh = await resolveHostFromFirebase(hostIdRef.current);
        if (fresh && fresh.url && normalizeUrl(fresh.url) !== targetUrl) {
          connectSocket(fresh.url, connToken, hostIdRef.current);
        }
      }
    });
    socket.on('paired', (data) => {
      if (data.status === 'success') {
        setPaired(true);
        setStatusText('Connected: ' + (data.pc_name || 'Tilux-PC'));
        setPcName(data.pc_name || 'Tilux-PC');
        if (data.host_id) {
          hostIdRef.current = data.host_id;
          AsyncStorage.setItem('tilux_host_id', data.host_id);
        }
        AsyncStorage.setItem('tilux_url', targetUrl);
        AsyncStorage.setItem('tilux_token', connToken);
      } else {
        Alert.alert('Pairing Failed', 'Invalid token or unauthorized PC connection.');
        setStatusText('Unauthorized');
      }
    });
    socket.on('agent_status', (data) => {
      setLoading(true);
      if (data && data.status) {
        setStatusDetail(String(data.status).slice(0, 80));
      }
    });
    socket.on('agent_events', (data) => {
      if (!data) return;
      if (data.session_id && sessionIdRef.current && data.session_id !== sessionIdRef.current) return;
      if (data.status) {
        setStatusDetail(String(data.status).slice(0, 80));
      } else if (Array.isArray(data.events) && data.events.length > 0) {
        const lastEv = data.events[data.events.length - 1];
        if (lastEv && lastEv.content) {
          setStatusDetail(String(lastEv.content).slice(0, 80));
        }
      }
      if (Array.isArray(data.events) && data.events.length > 0) {
        const nested = [];
        data.events.forEach((ev) => {
          const kids = ev && Array.isArray(ev.children) ? ev.children : [];
          kids.forEach((k) => {
            if (k && k.content) nested.push(String(k.content).slice(0, 120));
          });
        });
        setSubEvents(nested);
      }
    });
    socket.on('agent_plan', (data) => {
      if (!data) return;
      if (data.session_id && sessionIdRef.current && data.session_id !== sessionIdRef.current) return;
      const steps = Array.isArray(data.steps) ? data.steps : [];
      const cleanSteps = [];
      steps.forEach((st) => {
        if (!st || !st.title) return;
        const raw = String(st.status || 'pending').toLowerCase();
        const stt = ['pending', 'in_progress', 'done', 'failed', 'skipped'].includes(raw) ? raw : 'pending';
        cleanSteps.push({ title: String(st.title).slice(0, 90), status: stt });
      });
      setPlan(cleanSteps);
    });
    socket.on('agent_token', (data) => {
      if (!data || typeof data.text !== 'string') return;
      if (data.session_id && sessionIdRef.current && data.session_id !== sessionIdRef.current) return;
      setLoading(true);
      setStreamingReply(data.text);
    });
    socket.on('agent_reply', (data) => {
      if (data && data.session_id && sessionIdRef.current && data.session_id !== sessionIdRef.current) return;
      setLoading(false);
      setStreamingReply('');
      setSubEvents([]);
      setStatusDetail('Tilux is processing on PC...');
      if (data && data.session_id) {
        sessionIdRef.current = data.session_id;
        setSessionId(data.session_id);
      }
      if (data && data.reply) {
        setMessages(prev => [...prev, { id: Date.now().toString(), sender: 'ai', text: data.reply, worked_for: data.worked_for }]);
      }
    });
    socket.on('error', (err) => {
      setLoading(false);
      setStreamingReply('');
      setStatusDetail('Tilux is processing on PC...');
      Alert.alert('Gateway Error', (err && err.message) ? err.message : 'Unable to process remote request.');
    });
    socket.on('disconnect', () => {
      setStatusText('Disconnected');
      setPaired(false);
    });
  };

  const handleManualPair = async () => {
    Keyboard.dismiss();
    const rawTarget = (serverUrl || '').trim();
    if (!rawTarget || !token) {
      Alert.alert('Error', 'Please enter PC Server URL (or Host ID) and Pairing Token.');
      return;
    }
    if (rawTarget.startsWith('tilux_host_')) {
      setStatusText('Looking up PC...');
      const fresh = await resolveHostFromFirebase(rawTarget);
      if (fresh && fresh.url) {
        hostIdRef.current = rawTarget;
        if (fresh.pcName) setPcName(fresh.pcName);
        connectSocket(fresh.url, token, rawTarget);
        return;
      }
      Alert.alert('Host Offline', 'Could not resolve an online URL for that Host ID.');
      setStatusText('Disconnected');
      return;
    }
    const fixedUrl = normalizeUrl(rawTarget);
    setServerUrl(fixedUrl);
    connectSocket(fixedUrl, token);
  };

  const openScanner = async () => {
    scanLock.current = false;
    if (Platform.OS === 'web') {
      const secure = typeof window !== 'undefined' && window.isSecureContext;
      if (!secure) {
        Alert.alert('Camera Blocked in Browser', 'Browsers only allow the camera on HTTPS or localhost. Open the app in Expo Go instead, or enter the URL and token manually.');
        return;
      }
    }
    if (!permission || !permission.granted) {
      const res = await requestPermission();
      if (!res || !res.granted) {
        Alert.alert('Camera Permission Needed', 'Allow camera access to scan the pairing QR code.');
        return;
      }
    }
    setShowScanner(true);
  };

  const handleBarcodeScanned = async ({ data }) => {
    if (scanLock.current) return;
    scanLock.current = true;
    let url = '', tok = '', name = '', hostId = '', localUrl = '';
    try {
      const obj = JSON.parse(data);
      url = obj.url || obj.server || obj.serverUrl || '';
      localUrl = obj.local_url || '';
      tok = obj.token || obj.pair_token || obj.pairToken || '';
      name = obj.pc_name || obj.pcName || '';
      hostId = obj.host_id || obj.hostId || '';
    } catch (e) {
      const urlMatch = data.match(/(https?:\/\/[^\s"'<>]+)/i);
      if (urlMatch) url = urlMatch[1];
      const tokMatch = data.match(/token=([^&\s"']+)/i) || data.match(/(tilux_pair_[a-zA-Z0-9_-]+)/i);
      if (tokMatch) tok = tokMatch[1] || tokMatch[0];
      const hostMatch = data.match(/(tilux_host_[a-zA-Z0-9_-]+)/i);
      if (hostMatch) hostId = hostMatch[1];
    }
    setShowScanner(false);

    if (hostId && (!url || url.startsWith('http://'))) {
      const fresh = await resolveHostFromFirebase(hostId);
      if (fresh) {
        if (fresh.url) url = fresh.url;
        if (fresh.localUrl && !localUrl) localUrl = fresh.localUrl;
        if (fresh.pcName && !name) name = fresh.pcName;
      }
    }
    if (!url && localUrl) url = localUrl;

    if (url && tok) {
      if (name) setPcName(name);
      if (hostId) hostIdRef.current = hostId;
      setServerUrl(url);
      setToken(tok);
      setTimeout(() => connectSocket(url, tok, hostId), 300);
    } else if (url) {
      setServerUrl(url);
      Alert.alert('URL Scanned', 'Got the PC address but no token. Enter the Pair Token and tap Connect.');
    } else {
      Alert.alert('Invalid QR', 'That QR code is not a Tilux pairing code.');
      scanLock.current = false;
    }
  };

  const sendPrompt = () => {
    if (!prompt.trim() || !socketRef.current) return;
    const userText = prompt.trim();
    setMessages(prev => [...prev, { id: Date.now().toString(), sender: 'user', text: userText }]);
    setPrompt('');
    setStreamingReply('');
    setPlan([]);
    setSubEvents([]);
    setStatusDetail('Sending to PC...');
    setLoading(true);
    socketRef.current.emit('send_prompt', { text: userText, token: tokenRef.current || token, session_id: sessionIdRef.current || sessionId });
  };

  const stopTask = () => {
    if (!socketRef.current) return;
    socketRef.current.emit('stop_task', { token: tokenRef.current || token, session_id: sessionIdRef.current || sessionId });
    setStreamingReply('');
    setSubEvents([]);
    setStatusDetail('Stopping task...');
    setLoading(false);
  };

  const disconnect = () => {
    if (socketRef.current) {
      try {
        socketRef.current.removeAllListeners();
        socketRef.current.disconnect();
      } catch (_) {}
    }
    AsyncStorage.multiRemove(['tilux_url', 'tilux_token', 'tilux_host_id']);
    setPaired(false);
    sessionIdRef.current = null;
    tokenRef.current = '';
    serverUrlRef.current = '';
    hostIdRef.current = '';
    setSessionId(null);
    setStreamingReply('');
    setPlan([]);
    setSubEvents([]);
    setLoading(false);
    setMessages([]);
    setStatusText('Disconnected');
  };

  const resolveMediaUrl = (rawPath) => {
    const clean = (rawPath || '').trim();
    if (!clean) return '';
    if (/^https?:\/\//i.test(clean)) return clean;
    const base = (serverUrlRef.current || serverUrl || '').replace(/\/+$/, '');
    if (!base) return clean;
    if (clean.startsWith('/api/file')) return `${base}${clean}`;
    const tok = encodeURIComponent(tokenRef.current || token || '');
    return `${base}/api/file?path=${encodeURIComponent(clean)}${tok ? `&token=${tok}` : ''}`;
  };

  const renderInlineText = (lineText, keyPrefix) => {
    const parts = [];
    const inlineRegex = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\)|https?:\/\/[^\s)]+)/g;
    let lastIdx = 0;
    let match;
    let idx = 0;
    while ((match = inlineRegex.exec(lineText)) !== null) {
      if (match.index > lastIdx) {
        parts.push(lineText.slice(lastIdx, match.index));
      }
      const tokenStr = match[0];
      if (tokenStr.startsWith('**') && tokenStr.endsWith('**')) {
        parts.push(<Text key={`${keyPrefix}-b-${idx++}`} style={styles.boldText}>{tokenStr.slice(2, -2)}</Text>);
      } else if (tokenStr.startsWith('`') && tokenStr.endsWith('`')) {
        parts.push(<Text key={`${keyPrefix}-c-${idx++}`} style={styles.inlineCode}>{tokenStr.slice(1, -1)}</Text>);
      } else if (tokenStr.startsWith('[')) {
        const mdLink = tokenStr.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);
        if (mdLink) {
          parts.push(
            <Text key={`${keyPrefix}-l-${idx++}`} style={styles.linkText} onPress={() => Linking.openURL(mdLink[2])}>
              {mdLink[1]}
            </Text>
          );
        } else {
          parts.push(tokenStr);
        }
      } else {
        parts.push(
          <Text key={`${keyPrefix}-u-${idx++}`} style={styles.linkText} onPress={() => Linking.openURL(tokenStr)}>
            {tokenStr}
          </Text>
        );
      }
      lastIdx = match.index + tokenStr.length;
    }
    if (lastIdx < lineText.length) {
      parts.push(lineText.slice(lastIdx));
    }
    return parts;
  };

  const renderFormattedMessage = (rawText, isUser) => {
    const textVal = String(rawText || '');
    if (isUser) {
      return <Text style={styles.bubbleText} selectable>{textVal}</Text>;
    }
    const segments = textVal.split(/(```[\s\S]*?```)/g);
    const activeBaseTok = tokenRef.current || token || '';
    const imgHeaders = activeBaseTok ? { 'X-Pair-Token': activeBaseTok } : undefined;

    return (
      <View>
        {segments.map((seg, segIdx) => {
          if (!seg) return null;
          if (seg.startsWith('```') && seg.endsWith('```')) {
            const inner = seg.replace(/^```[^\n]*\n?/, '').replace(/\n?```$/, '');
            return (
              <View key={`code-${segIdx}`} style={styles.codeBlock}>
                <Text style={styles.codeBlockText} selectable>{inner}</Text>
              </View>
            );
          }
          const lines = seg.split('\n');
          return lines.map((line, lineIdx) => {
            const imgMatch = line.trim().match(/^!\[([^\]]*)\]\(([^)]+)\)$/);
            if (imgMatch) {
              const uri = resolveMediaUrl(imgMatch[2]);
              if (uri) {
                return (
                  <Image
                    key={`img-${segIdx}-${lineIdx}`}
                    source={{ uri, headers: imgHeaders }}
                    style={styles.inlineImage}
                    resizeMode="cover"
                  />
                );
              }
            }
            const headingMatch = line.match(/^(#{1,3})\s+(.*)$/);
            if (headingMatch) {
              return (
                <Text key={`h-${segIdx}-${lineIdx}`} style={styles.headingText} selectable>
                  {renderInlineText(headingMatch[2], `h-${segIdx}-${lineIdx}`)}
                </Text>
              );
            }
            if (!line.trim()) {
              return <View key={`sp-${segIdx}-${lineIdx}`} style={{ height: 6 }} />;
            }
            return (
              <Text key={`p-${segIdx}-${lineIdx}`} style={styles.bubbleText} selectable>
                {renderInlineText(line, `p-${segIdx}-${lineIdx}`)}
              </Text>
            );
          });
        })}
      </View>
    );
  };

  return (
    <KeyboardAvoidingView
      style={styles.root}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      keyboardVerticalOffset={Platform.OS === 'ios' ? 0 : 0}
    >
      <SafeAreaView style={styles.container}>
        <StatusBar barStyle="light-content" backgroundColor="#0B0E14" />

        <View style={styles.header}>
          <Text style={styles.title}>TILUX <Text style={styles.titleAccent}>REMOTE</Text></Text>
          <View style={[styles.badge, paired ? styles.badgeOn : styles.badgeOff]}>
            <View style={[styles.dot, paired ? styles.dotOn : styles.dotOff]} />
            <Text style={styles.badgeText} numberOfLines={1}>{statusText}</Text>
          </View>
        </View>

        {!paired ? (
          <ScrollView
            contentContainerStyle={styles.pairScroll}
            keyboardShouldPersistTaps="handled"
            showsVerticalScrollIndicator={false}
          >
            <View style={styles.card}>
              <Text style={styles.pairTitle}>Pair with Tilux PC</Text>
              <Text style={styles.pairSub}>
                Scan the QR code shown in the Tilux window on your PC, or enter the details manually.
              </Text>

              <TouchableOpacity style={styles.scanButton} onPress={openScanner}>
                <Text style={styles.scanButtonText}>SCAN QR CODE</Text>
              </TouchableOpacity>
              {Platform.OS === 'web' ? (
                <Text style={styles.webHint}>
                  Browsers need HTTPS for the camera. Open this app in Expo Go for scanning.
                </Text>
              ) : null}

              <View style={styles.divider}>
                <View style={styles.divLine} />
                <Text style={styles.divText}>OR MANUAL</Text>
                <View style={styles.divLine} />
              </View>

              <Text style={styles.label}>PC SERVER URL</Text>
              <TextInput
                style={styles.input}
                placeholder="http://192.168.1.100:8932"
                placeholderTextColor="#64748B"
                value={serverUrl}
                onChangeText={setServerUrl}
                autoCapitalize="none"
                autoCorrect={false}
                keyboardType="url"
              />

              <Text style={styles.label}>PAIRING TOKEN</Text>
              <TextInput
                style={styles.input}
                placeholder="tilux_pair_xxxxxxxx"
                placeholderTextColor="#64748B"
                value={token}
                onChangeText={setToken}
                autoCapitalize="none"
                autoCorrect={false}
              />

              <TouchableOpacity style={styles.connectButton} onPress={handleManualPair}>
                <Text style={styles.connectButtonText}>Connect to PC</Text>
              </TouchableOpacity>
            </View>
          </ScrollView>
        ) : (
          <View style={styles.chat}>
            <FlatList
              ref={listRef}
              data={messages}
              keyExtractor={item => item.id}
              keyboardShouldPersistTaps="handled"
              onContentSizeChange={() => listRef.current && listRef.current.scrollToEnd({ animated: true })}
              renderItem={({ item }) => (
                <View style={[styles.bubble, item.sender === 'user' ? styles.userBubble : styles.aiBubble]}>
                  {renderFormattedMessage(item.text, item.sender === 'user')}
                  {item.worked_for ? (
                    <View style={styles.workedForBadge}>
                      <Text style={styles.workedForText}>⏱ Worked for {item.worked_for}</Text>
                    </View>
                  ) : null}
                </View>
              )}
              ListFooterComponent={
                streamingReply ? (
                  <View style={[styles.bubble, styles.aiBubble]}>
                    {renderFormattedMessage(streamingReply, false)}
                  </View>
                ) : null
              }
              ListEmptyComponent={
                streamingReply ? null : (
                  <Text style={styles.emptyText}>
                    Connected to {pcName}. Ask Tilux to control this PC.
                  </Text>
                )
              }
              contentContainerStyle={styles.messageList}
            />

            {plan.length > 0 && (
              <View style={styles.planCard}>
                <View style={styles.planHeader}>
                  <Text style={styles.planTitle}>PLAN</Text>
                  <Text style={styles.planCount}>
                    {plan.filter((s) => s.status === 'done').length}/{plan.length}
                  </Text>
                </View>
                <ScrollView style={styles.planScroll} nestedScrollEnabled showsVerticalScrollIndicator={false}>
                  {plan.map((step, idx) => (
                    <View key={`${idx}-${step.title}`} style={styles.planRow}>
                      <Text
                        style={[
                          styles.planMark,
                          step.status === 'done' && styles.planMarkDone,
                          step.status === 'in_progress' && styles.planMarkActive,
                          step.status === 'failed' && styles.planMarkFailed
                        ]}
                      >
                        {step.status === 'done' ? '\u2713' : step.status === 'in_progress' ? '\u25D0' : step.status === 'failed' ? '\u2715' : step.status === 'skipped' ? '\u2013' : '\u25CB'}
                      </Text>
                      <Text
                        style={[styles.planStepText, step.status === 'done' && styles.planStepDone]}
                        numberOfLines={2}
                      >
                        {step.title}
                      </Text>
                    </View>
                  ))}
                </ScrollView>
              </View>
            )}

            {loading && subEvents.length > 0 && (
              <View style={styles.subLogBox}>
                {subEvents.slice(-4).map((line, i) => (
                  <Text key={`${i}-${line}`} style={styles.subLogLine} numberOfLines={1}>
                    {'\u2514 '}{line}
                  </Text>
                ))}
              </View>
            )}

            {loading && (
              <View style={styles.loadingRow}>
                <ActivityIndicator size="small" color="#00F2FE" />
                <Text style={styles.loadingText} numberOfLines={1}>{statusDetail}</Text>
                <TouchableOpacity style={styles.stopChipButton} onPress={stopTask}>
                  <Text style={styles.stopChipText}>Stop</Text>
                </TouchableOpacity>
              </View>
            )}

            <View style={styles.inputDock}>
              <TextInput
                style={styles.chatInput}
                placeholder="Ask Tilux to control PC..."
                placeholderTextColor="#64748B"
                value={prompt}
                onChangeText={setPrompt}
                multiline={true}
              />
              {loading ? (
                <TouchableOpacity style={[styles.sendButton, styles.stopButton]} onPress={stopTask}>
                  <Text style={styles.stopButtonText}>■</Text>
                </TouchableOpacity>
              ) : (
                <TouchableOpacity style={styles.sendButton} onPress={sendPrompt}>
                  <Text style={styles.sendButtonText}>&gt;</Text>
                </TouchableOpacity>
              )}
            </View>

            <TouchableOpacity onPress={disconnect} style={styles.disconnectRow}>
              <Text style={styles.disconnectText}>Disconnect</Text>
            </TouchableOpacity>
          </View>
        )}
      </SafeAreaView>

      <Modal visible={showScanner} animationType="slide" onRequestClose={() => setShowScanner(false)}>
        <View style={styles.scannerContainer}>
          <CameraView
            style={StyleSheet.absoluteFillObject}
            facing="back"
            barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
            onBarcodeScanned={showScanner ? handleBarcodeScanned : undefined}
          />
          <View style={styles.scanOverlay} pointerEvents="box-none">
            <View style={styles.scanFrame} />
            <Text style={styles.scanHint}>Point at the QR code on your Tilux PC</Text>
            <TouchableOpacity style={styles.cancelButton} onPress={() => setShowScanner(false)}>
              <Text style={styles.cancelButtonText}>Cancel</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#0B0E14' },
  container: { flex: 1, backgroundColor: '#0B0E14' },

  header: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center',
    paddingHorizontal: 16, paddingVertical: 14,
    borderBottomWidth: 1, borderBottomColor: '#1E293B',
  },
  title: { fontSize: 18, fontWeight: '800', color: '#FFFFFF', letterSpacing: 1 },
  titleAccent: { color: '#00F2FE' },
  badge: {
    flexDirection: 'row', alignItems: 'center', paddingHorizontal: 10, paddingVertical: 5,
    borderRadius: 20, maxWidth: 180,
  },
  badgeOn: { backgroundColor: 'rgba(16,185,129,0.15)', borderWidth: 1, borderColor: 'rgba(16,185,129,0.4)' },
  badgeOff: { backgroundColor: 'rgba(239,68,68,0.15)', borderWidth: 1, borderColor: 'rgba(239,68,68,0.4)' },
  dot: { width: 6, height: 6, borderRadius: 3, marginRight: 6 },
  dotOn: { backgroundColor: '#10B981' },
  dotOff: { backgroundColor: '#EF4444' },
  badgeText: { fontSize: 12, color: '#E2E8F0', fontWeight: '600', flexShrink: 1 },

  pairScroll: { flexGrow: 1, justifyContent: 'center', padding: 20 },
  card: { backgroundColor: '#111827', borderRadius: 20, padding: 22, borderWidth: 1, borderColor: '#1F2937' },
  pairTitle: { fontSize: 22, fontWeight: '700', color: '#FFFFFF', textAlign: 'center' },
  pairSub: { fontSize: 13, color: '#94A3B8', textAlign: 'center', marginTop: 8, marginBottom: 20, lineHeight: 18 },
  scanButton: { backgroundColor: '#00F2FE', borderRadius: 14, paddingVertical: 17, alignItems: 'center' },
  scanButtonText: { color: '#0B0E14', fontSize: 15, fontWeight: '800', letterSpacing: 1 },
  webHint: { color: '#F59E0B', fontSize: 11, textAlign: 'center', marginTop: 10, lineHeight: 15 },
  divider: { flexDirection: 'row', alignItems: 'center', marginVertical: 20 },
  divLine: { flex: 1, height: 1, backgroundColor: '#1F2937' },
  divText: { color: '#475569', fontSize: 10, fontWeight: '700', letterSpacing: 1, marginHorizontal: 10 },
  label: { color: '#64748B', fontSize: 10, fontWeight: '700', letterSpacing: 1, marginBottom: 6, marginTop: 4 },
  input: {
    backgroundColor: '#0B0E14', borderRadius: 12, paddingHorizontal: 14, paddingVertical: 13,
    color: '#FFFFFF', fontSize: 14, borderWidth: 1, borderColor: '#334155', marginBottom: 12,
  },
  connectButton: { backgroundColor: '#0284C7', borderRadius: 14, paddingVertical: 16, alignItems: 'center', marginTop: 6 },
  connectButtonText: { color: '#FFFFFF', fontSize: 15, fontWeight: '700' },

  chat: { flex: 1 },
  messageList: { padding: 16, flexGrow: 1 },
  emptyText: { color: '#475569', fontSize: 13, textAlign: 'center', marginTop: 40, lineHeight: 19 },
  bubble: { maxWidth: '82%', padding: 13, borderRadius: 16, marginBottom: 10 },
  userBubble: { alignSelf: 'flex-end', backgroundColor: '#0284C7', borderBottomRightRadius: 4 },
  aiBubble: { alignSelf: 'flex-start', backgroundColor: '#1E293B', borderWidth: 1, borderColor: '#334155', borderBottomLeftRadius: 4 },
  bubbleText: { color: '#FFFFFF', fontSize: 14, lineHeight: 20 },
  headingText: { color: '#FFFFFF', fontSize: 15, fontWeight: '700', lineHeight: 22, marginTop: 4, marginBottom: 2 },
  boldText: { fontWeight: '700', color: '#FFFFFF' },
  inlineCode: { fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace', backgroundColor: 'rgba(15,23,42,0.85)', color: '#67E8F9', paddingHorizontal: 4, borderRadius: 4, fontSize: 13 },
  codeBlock: { backgroundColor: '#0B0E14', borderWidth: 1, borderColor: '#334155', borderRadius: 10, padding: 10, marginVertical: 6 },
  codeBlockText: { fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace', color: '#E2E8F0', fontSize: 12, lineHeight: 18 },
  linkText: { color: '#38BDF8', textDecorationLine: 'underline' },
  inlineImage: { width: 220, height: 150, borderRadius: 10, marginVertical: 6, backgroundColor: '#0F172A' },
  loadingRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'center', paddingVertical: 8, paddingHorizontal: 14 },
  loadingText: { color: '#00F2FE', fontSize: 12, marginLeft: 8, flexShrink: 1 },
  stopChipButton: { marginLeft: 10, backgroundColor: 'rgba(239,68,68,0.18)', borderWidth: 1, borderColor: 'rgba(239,68,68,0.5)', paddingHorizontal: 10, paddingVertical: 4, borderRadius: 12 },
  stopChipText: { color: '#FCA5A5', fontSize: 11, fontWeight: '700' },

  inputDock: {
    flexDirection: 'row', alignItems: 'flex-end', paddingHorizontal: 12, paddingTop: 10, paddingBottom: 10,
    borderTopWidth: 1, borderTopColor: '#1E293B', backgroundColor: '#0B0E14',
  },
  chatInput: {
    flex: 1, backgroundColor: '#1E293B', borderRadius: 22, paddingHorizontal: 16, paddingVertical: 11,
    color: '#FFFFFF', fontSize: 14, marginRight: 10, borderWidth: 1, borderColor: '#334155', maxHeight: 110,
  },
  sendButton: { width: 46, height: 46, borderRadius: 23, backgroundColor: '#00F2FE', alignItems: 'center', justifyContent: 'center' },
  stopButton: { backgroundColor: '#EF4444' },
  sendButtonText: { color: '#0B0E14', fontSize: 18, fontWeight: 'bold' },
  stopButtonText: { color: '#FFFFFF', fontSize: 14, fontWeight: 'bold' },
  disconnectRow: { alignItems: 'center', paddingBottom: 8 },
  disconnectText: { color: '#64748B', fontSize: 12, textDecorationLine: 'underline' },

  scannerContainer: { flex: 1, backgroundColor: '#000' },
  scanOverlay: { ...StyleSheet.absoluteFillObject, alignItems: 'center', justifyContent: 'center' },
  scanFrame: { width: 240, height: 240, borderWidth: 3, borderColor: '#00F2FE', borderRadius: 16 },
  scanHint: { color: '#FFFFFF', fontSize: 14, marginTop: 24, fontWeight: '600' },
  cancelButton: { marginTop: 40, paddingHorizontal: 32, paddingVertical: 12, borderRadius: 24, backgroundColor: 'rgba(255,255,255,0.15)' },
  cancelButtonText: { color: '#FFFFFF', fontSize: 15, fontWeight: '700' },
  workedForBadge: {
    marginTop: 6,
    alignSelf: 'flex-start',
    backgroundColor: 'rgba(255,255,255,0.06)',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: 'rgba(255,255,255,0.1)'
  },
  workedForText: {
    color: '#94A3B8',
    fontSize: 11,
    fontWeight: '500'
  },
  planCard: {
    marginHorizontal: 14,
    marginBottom: 6,
    borderRadius: 12,
    backgroundColor: 'rgba(0,242,254,0.05)',
    borderWidth: 1,
    borderColor: 'rgba(0,242,254,0.18)',
    paddingHorizontal: 10,
    paddingTop: 7,
    paddingBottom: 5
  },
  planHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 4
  },
  planTitle: {
    color: '#00F2FE',
    fontSize: 10,
    fontWeight: '800',
    letterSpacing: 1.2
  },
  planCount: {
    color: '#94A3B8',
    fontSize: 10,
    fontWeight: '700'
  },
  planScroll: {
    maxHeight: 92
  },
  planRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    paddingVertical: 2
  },
  planMark: {
    color: '#64748B',
    fontSize: 11,
    width: 16,
    fontWeight: '700'
  },
  planMarkDone: { color: '#34D399' },
  planMarkActive: { color: '#00F2FE' },
  planMarkFailed: { color: '#F87171' },
  planStepText: {
    flex: 1,
    color: '#CBD5E1',
    fontSize: 11.5,
    lineHeight: 15
  },
  planStepDone: {
    color: '#64748B',
    textDecorationLine: 'line-through'
  },
  subLogBox: {
    marginHorizontal: 14,
    marginBottom: 6,
    paddingLeft: 10,
    borderLeftWidth: 2,
    borderLeftColor: 'rgba(0,242,254,0.25)'
  },
  subLogLine: {
    color: '#7C8BA1',
    fontSize: 10.5,
    fontStyle: 'italic',
    lineHeight: 14
  },
});
